"""VL Spotting 行级坐标 → 逐字框二级对齐（rec-only CTC 列对齐）。

PaddleOCR-VL-1.6/1.8 的 spotting 模式只返回文本行四点坐标（无字级坐标，
模型为自回归生成式解码，不存在 CTC 特征列）。本模块把 PP-OCR 的逐字框
生成方法作为二级后处理嫁接到行级框之上：

1. 按 spotting 行框裁剪行图；竖排（高>宽）行旋转 90° 转横排；
2. 用 PP-OCR 识别（return_word_box）取每个字/词的有效列框：
   - 本地模式：本地 PP-OCRv6 rec-only 推理（进程内，需 paddle + 本地模型）；
   - 远程模式：PP-OCRv5 产线 serving（returnWordBox=true，一次 HTTP 请求
     返回 text_word / text_word_boxes），供无 paddle 的打包版使用；
3. 逆映射回页面坐标（旋转行的 x′↔纵、y′↔横 互换）；
4. VL 文本与识别文本做 LCS 逐字对齐，未对齐字符沿阅读方向插值或外推；
5. 对齐率过低的行整行回退行级框，避免"文字改了框没改"的错位。

两条路径均缺失（无本地 paddle、无 token/远程服务不可达）时
enrich_spotting_items 返回 None，调用方保持原有行级结果，整体优雅降级。
"""

import base64
import io
import json
import os
import shutil
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_LOCK = threading.Lock()
_STATE = {}

_REMOTE_TIMEOUT = 45
# PP-OCR 产线社区服务化端点（支持 returnWordBox）；可用环境变量覆盖
DEFAULT_REMOTE_URL = "https://c3r4i3u4t7z5ker2.aistudio-app.com/ocr"


def _log(msg):
    """诊断日志：宿主进程（launcher/server）可注入 _STATE['log_fn'] 接入运行日志。

    源码模式下 print 只到控制台、不进 mike_ocr.log，因此宿主必须注入；
    未注入时退回 print（本地脚本/探针场景）。
    """
    fn = _STATE.get("log_fn")
    if fn:
        try:
            fn(msg)
            return
        except Exception:
            pass
    print(msg, flush=True)


def _app_root():
    try:
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except Exception:
        return os.getcwd()


def _candidate_model_roots():
    roots = []
    for key in ("PPOCR_V6_MODEL_DIR", "MIKE_OCR_MODEL_PACKAGES_DIR"):
        value = os.environ.get(key, "").strip()
        if value and os.path.isdir(value):
            roots.append(value)
    roots.append(os.path.join(_app_root(), "model_packages", "PP-OCRv6"))
    runtime_root = os.environ.get("MIKE_OCR_APP_ROOT", "").strip()
    if runtime_root:
        roots.append(os.path.join(runtime_root, "model_packages", "PP-OCRv6"))
    return roots


def _find_rec_model_dir():
    """定位本地识别模型目录；优先 medium，其次 small，再次任意 *_rec_infer。"""
    prefer = ("PP-OCRv6_medium_rec_infer", "PP-OCRv6_small_rec_infer")
    for root in _candidate_model_roots():
        if not os.path.isdir(root):
            continue
        for name in prefer:
            candidate = os.path.join(root, name)
            if os.path.isfile(os.path.join(candidate, "inference.yml")):
                return candidate
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            if name.endswith("_rec_infer") and os.path.isfile(
                os.path.join(root, name, "inference.yml")
            ):
                return os.path.join(root, name)
    return None


def _ascii_safe_dir(path):
    """paddle inference C++ 层读 inference.json 在含中文路径下会失败，
    此时把模型目录复制到纯 ASCII 临时路径并复用。"""
    try:
        path.encode("ascii")
        return path
    except UnicodeEncodeError:
        pass
    cache_root = os.path.join(tempfile.gettempdir(), "mike_char_align_models")
    key = os.path.basename(os.path.normpath(path)) or "rec_model"
    target = os.path.join(cache_root, key)
    marker = os.path.join(target, ".mike_ready")
    if os.path.isfile(marker):
        return target
    os.makedirs(target, exist_ok=True)
    shutil.copytree(path, target, dirs_exist_ok=True)
    with open(marker, "w", encoding="utf-8"):
        pass
    return target


def _get_recognizer():
    """惰性加载本地识别模型；进程内缓存。依赖或模型缺失时抛异常。"""
    cached = _STATE.get("recognizer")
    if cached is not None:
        return cached
    import numpy  # noqa: F401  paddleocr 的前置依赖，提前失败更清晰

    from paddleocr import TextRecognition

    model_dir = _find_rec_model_dir()
    if not model_dir:
        raise RuntimeError("未找到本地 PP-OCR 识别模型（*_rec_infer）")
    model_name = os.path.basename(os.path.normpath(model_dir)).replace("_infer", "")
    model_dir = _ascii_safe_dir(model_dir)
    recognizer = TextRecognition(model_name=model_name, model_dir=model_dir)
    _STATE["recognizer"] = recognizer
    return recognizer


def _lcs_align(a, b):
    """返回序列 a、b 的最长公共子序列匹配对 [(i, j), ...]，保序。

    行文本只有数十字，O(n·m) 矩阵开销可忽略。
    """
    n, m = len(a), len(b)
    if not n or not m:
        return []
    dp_full = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        ai = a[i - 1]
        row = dp_full[i]
        row_prev = dp_full[i - 1]
        for j in range(1, m + 1):
            if ai == b[j - 1]:
                row[j] = row_prev[j - 1] + 1
            else:
                left = row[j - 1]
                up = row_prev[j]
                row[j] = left if left >= up else up
    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        if a[i - 1] == b[j - 1]:
            pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif dp_full[i - 1][j] >= dp_full[i][j - 1]:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def _crop_line(item, page_image):
    """按行级条目从整页图裁出行图；返回 (crop, cx0, cy0, vertical) 或 None。"""
    text = str(item.get("text") or "")
    if not [c for c in text if not c.isspace()]:
        return None
    location = item.get("location") or {}
    try:
        left = float(location.get("left"))
        top = float(location.get("top"))
        width = float(location.get("width"))
        height = float(location.get("height"))
    except (TypeError, ValueError):
        return None
    page_w, page_h = page_image.size
    pad = 2
    cx0 = max(0, int(left) - pad)
    cy0 = max(0, int(top) - pad)
    cx1 = min(page_w, int(left + width) + pad)
    cy1 = min(page_h, int(top + height) + pad)
    if cx1 - cx0 < 4 or cy1 - cy0 < 4:
        return None
    vertical = height > width * 1.2
    crop = page_image.crop((cx0, cy0, cx1, cy1))
    return crop, cx0, cy0, vertical


def _transpose_rotate90(crop):
    from PIL import Image

    try:
        return crop.transpose(Image.ROTATE_90)
    except AttributeError:  # Pillow >= 10
        return crop.transpose(Image.Transpose.ROTATE_90)


def _unmap_box_vertical(box, cx0, cy0, rh):
    """ROTATE_90 逆映射：X = cx0 + (rh − y′)，Y = cy0 + x′。box=(x1,y1,x2,y2)。"""
    x1, y1, x2, y2 = box
    return (
        cx0 + (rh - y2),
        cy0 + x1,
        cx0 + (rh - y1),
        cy0 + x2,
    )


def _build_char_items(text, pairs, vl_chars, rec_char_seq, box_of_rec_index, vertical=False):
    """LCS 匹配对 + 几何插值/外推 → 字级条目列表。"""
    matched = len(pairs)
    denominator = max(len(vl_chars), len(rec_char_seq))
    if not matched or matched < denominator * 0.5:
        return None
    vl2box = {}
    for vi, ri in pairs:
        vl2box[vi] = box_of_rec_index(ri)
    known = sorted(vl2box)

    # Spotting 识别文本里漏掉的字符可能让多个 VL 字映射到同一个 rec 框。
    # 把这类连续重框沿阅读方向拆开，避免多个字框完全重叠、视觉上像缺框。
    i = 0
    while i < len(known):
        j = i + 1
        base = vl2box[known[i]]
        while j < len(known):
            candidate = vl2box[known[j]]
            if max(abs(a - b) for a, b in zip(base, candidate)) > 0.5:
                break
            j += 1
        if j - i > 1:
            x0, y0, x1, y1 = base
            count = j - i
            for offset, vi in enumerate(known[i:j]):
                if vertical:
                    vl2box[vi] = (x0, y0 + (y1 - y0) * offset / count,
                                  x1, y0 + (y1 - y0) * (offset + 1) / count)
                else:
                    vl2box[vi] = (x0 + (x1 - x0) * offset / count, y0,
                                  x0 + (x1 - x0) * (offset + 1) / count, y1)
        i = j

    for vi in range(len(vl_chars)):
        if vi in vl2box:
            continue
        prev_k = max([k for k in known if k < vi], default=None)
        next_k = min([k for k in known if k > vi], default=None)
        if prev_k is not None and next_k is not None:
            t = (vi - prev_k) / (next_k - prev_k)
            before, after = vl2box[prev_k], vl2box[next_k]
            # 插值四条边，而不是只插值 x；否则竖排中间漏识的字会叠在前一字上。
            vl2box[vi] = tuple(a + t * (b - a) for a, b in zip(before, after))
        else:
            # 行首/行尾漏识时按相邻两个已知字框的中心距外推，避免复制端点框。
            if vi < known[0] and len(known) >= 2:
                anchor_k, ref_k = known[0], known[1]
            elif vi > known[-1] and len(known) >= 2:
                anchor_k, ref_k = known[-1], known[-2]
            else:
                anchor_k = prev_k if prev_k is not None else next_k
                ref_k = None
            anchor = vl2box[anchor_k]
            aw, ah = anchor[2] - anchor[0], anchor[3] - anchor[1]
            acx, acy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
            if ref_k is not None:
                ref = vl2box[ref_k]
                rcx, rcy = (ref[0] + ref[2]) / 2, (ref[1] + ref[3]) / 2
                t = (vi - anchor_k) / (ref_k - anchor_k)
                cx, cy = acx + t * (rcx - acx), acy + t * (rcy - acy)
            else:
                # 仅有一个锚点时，按该字框的高（竖排）或宽（横排）估计字距。
                step = ah if vertical else aw
                cx = acx + (0 if vertical else (vi - anchor_k) * step)
                cy = acy + ((vi - anchor_k) * step if vertical else 0)
            vl2box[vi] = (cx - aw / 2, cy - ah / 2, cx + aw / 2, cy + ah / 2)
    char_items = []
    for vi, ch in enumerate(vl_chars):
        box = vl2box.get(vi)
        if not box:
            continue
        x0, y0, x1, y1 = box
        char_items.append({
            "text": ch,
            "location": {
                "left": x0, "top": y0,
                "width": max(1.0, x1 - x0), "height": max(1.0, y1 - y0),
                "normalized": False, "source": "paddle_vl_char",
            },
        })
    return char_items if char_items else None


def _align_line(item, page_image):
    """本地模式：单个行级条目细化为字级条目列表；失败时返回 None（整行回退）。"""
    import numpy as np
    from paddlex.inference.pipelines.components.common.cal_ocr_word_box import (
        cal_ocr_word_box,
    )

    text = str(item.get("text") or "")
    vl_chars = [c for c in text if not c.isspace()]
    prepared = _crop_line(item, page_image)
    if not vl_chars or not prepared:
        return None
    crop, cx0, cy0, vertical = prepared
    if vertical:
        crop = _transpose_rotate90(crop)
    rw, rh = crop.size
    arr = np.asarray(crop, dtype=np.uint8)[:, :, ::-1]

    recognizer = _STATE.get("recognizer")
    with _LOCK:
        result = list(recognizer.predict(arr, return_word_box=True))[0]
    payload = result.json.get("res", result.json)
    rec_full = payload.get("rec_text") or []
    # rec_full = [文本, [特征列数, 字/词表, 有效列号表(, 类型表)]]
    if not rec_full or len(rec_full) < 2 or not isinstance(rec_full[1], (list, tuple)):
        return None
    rec_text = rec_full[0]
    word_info = rec_full[1]
    if not isinstance(rec_text, str) or not rec_text:
        return None

    # 行框=整个裁剪图；cal_ocr_word_box 按横排/竖排分支把列号映射为字框。
    # 这里输入已是横排（竖排行先旋转），横排分支即可。
    line_box = np.array([[0, 0], [rw, 0], [rw, rh], [0, rh]], dtype=np.float64)
    word_content, word_box_list = cal_ocr_word_box(rec_text, line_box, word_info)
    entries = list(zip(word_content, word_box_list))
    rec_char_seq = []
    rec_char_entry = []
    for ei, (entry_text, _) in enumerate(entries):
        for c in str(entry_text):
            if c.isspace():
                continue
            rec_char_seq.append(c)
            rec_char_entry.append(ei)
    if not rec_char_seq:
        return None

    pairs = _lcs_align(vl_chars, rec_char_seq)

    def box_of_rec_index(ri):
        _, wb = entries[rec_char_entry[ri]]
        wb = np.asarray(wb, dtype=np.float64)
        if vertical:
            # ROTATE_90 逆映射：X = cx0 + (rh - y′)，Y = cy0 + x′
            xs = cx0 + (rh - wb[:, 1])
            ys = cy0 + wb[:, 0]
        else:
            xs = cx0 + wb[:, 0]
            ys = cy0 + wb[:, 1]
        return float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())

    return _build_char_items(text, pairs, vl_chars, rec_char_seq, box_of_rec_index, vertical=vertical)


def _remote_recognize_line(jpeg_bytes, token, url, attempts=2):
    """远程模式：调 PP-OCR 产线 serving（returnWordBox=true）。

    返回 [(char, (x1, y1, x2, y2)), ...]（相对送入图像坐标）；失败返回 None。
    网络类错误最多重试一次，避免偶发抖动造成整行回退。
    """
    b64 = base64.b64encode(jpeg_bytes).decode()
    body = json.dumps({
        "file": b64, "fileType": 1,
        "useDocOrientationClassify": False,
        "useDocUnwarping": False,
        "useTextlineOrientation": False,
        "returnWordBox": True,
    }).encode()
    last_exc = None
    for attempt in range(max(1, attempts)):
        if attempt:
            time.sleep(1.0)
        req = urllib.request.Request(url, data=body, headers={
            "Authorization": f"token {token}",
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=_REMOTE_TIMEOUT, context=_get_ssl_context()) as resp:
                data = json.loads(resp.read())
            break
        except urllib.error.HTTPError as exc:
            # 4xx 参数/鉴权问题重试无意义，直接抛出
            if exc.code < 500 and exc.code != 429:
                raise
            last_exc = exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_exc = exc
    else:
        if last_exc is not None:
            raise last_exc
    words = []
    for ocr in data.get("result", {}).get("ocrResults", []):
        p = ocr.get("prunedResult", {}) or {}
        word_lists = p.get("text_word") or []
        box_lists = p.get("text_word_boxes") or []
        for word_line, box_line in zip(word_lists, box_lists):
            if len(box_line) <= len(words) and words:
                continue
            merged = []
            for w, b in zip(word_line, box_line):
                ch = str(w).strip()
                if not ch:
                    continue
                try:
                    x1, y1, x2, y2 = (float(v) for v in b[:4])
                except (TypeError, ValueError):
                    continue
                merged.append((ch, (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))))
            if len(merged) > len(words):
                words = merged
    return words or None


def _get_ssl_context():
    ctx = _STATE.get("ssl_context")
    if ctx is None:
        ctx = ssl.create_default_context()
        _STATE["ssl_context"] = ctx
    return ctx


def _segment_crop(crop, min_gap_ratio=0.10, min_seg_px=24):
    """在横排（已旋转）行图上按垂直空白带切段；返回 [(seg_img, x_offset), ...]。

    竖排列中常见多条短行被 VL 合并成一条（书名/卷号/牌记列），或一列内
    大小字混排——整条送 rec 召回极差（如 10 字只认出 4 字）。按空白带
    切开逐段识别，各段召回接近单行水平。

    纯 PIL 实现（列墨迹投影）：打包版/源码环境可能没有 numpy，不能依赖。
    行图尺寸小（最宽约千余像素），逐像素投影开销可忽略。
    """
    gray = crop.convert("L")
    w, h = gray.size
    if w < min_seg_px * 2 or h < 2:
        return [(crop, 0)]
    hist = gray.histogram()  # 256 bins
    total = w * h
    mn = next((i for i, c in enumerate(hist) if c), 0)
    mean = sum(i * c for i, c in enumerate(hist)) / max(1, total)
    # 自适应墨迹阈值：老化纸面背景偏暗，取 (min+mean)/2 兼顾白/黄底
    thr = (mn + int(mean)) // 2
    dark = bytes(1 if b < thr else 0 for b in gray.tobytes())
    ink = [0] * w
    for y in range(h):
        base = y * w
        row = dark[base:base + w]
        if 1 in row:
            for x, v in enumerate(row):
                if v:
                    ink[x] += 1
    has_ink = [c >= 2 for c in ink]
    gap = max(4, int(w * min_gap_ratio))
    segs = []
    start = None
    blank = 0
    for x in range(w):
        if has_ink[x]:
            if start is not None and blank >= gap and x - blank - start >= min_seg_px:
                segs.append((start, x - blank))
            if start is None:
                start = x
            blank = 0
        elif start is not None:
            blank += 1
    if start is not None:
        segs.append((start, w))
    if len(segs) <= 1:
        return [(crop, 0)]
    out = []
    for s0, s1 in segs:
        if s1 - s0 < min_seg_px:
            continue
        out.append((crop.crop((s0, 0, s1, h)), s0))
    return out or [(crop, 0)]


def _uniform_positional_pairs(vl_chars, rec_char_seq):
    """文本 LCS 失败但识别字数接近时，按位置比例构造配对 [(vi, ri), ...]。

    行内字符顺序固定（竖排列自上而下），识别漏字/错字只影响个数不影响
    顺序；ri 可以是小数，由相邻识别框插值，避免多个 VL 字复用同一识别框。
    """
    nv, nr = len(vl_chars), len(rec_char_seq)
    if nv < 2 or nr < 1 or nr < nv * 0.5:
        return []
    if nr == 1:
        return [(vi, 0.0) for vi in range(nv)]
    return [(vi, vi * (nr - 1) / (nv - 1)) for vi in range(nv)]


def _align_line_remote(item, page_image, token, url):
    """远程模式：单个行级条目细化为字级条目列表；失败时返回 None。

    三级策略：整条识别 LCS 对齐 → 整条识别失败时按位置均匀映射 →
    两者都失败（且行足够长）切段重识别后再走前两级。
    """
    text = str(item.get("text") or "")
    vl_chars = [c for c in text if not c.isspace()]
    prepared = _crop_line(item, page_image)
    if not vl_chars or not prepared:
        return None
    crop, cx0, cy0, vertical = prepared
    if vertical:
        crop = _transpose_rotate90(crop)
    # 旋转后图像的高度 = 原始竖排裁剪宽度，逆映射的 X 基准
    rh = crop.size[1]

    def recognize_regions(regions):
        """[(seg_img, x_offset)] → [(char, box), ...]（crop 坐标）；失败 None。"""
        words = []
        for seg_img, x_off in regions:
            buf = io.BytesIO()
            seg_img.save(buf, format="JPEG", quality=92)
            seg_words = _remote_recognize_line(buf.getvalue(), token, url)
            if not seg_words:
                return None
            for ch, (x1, y1, x2, y2) in seg_words:
                words.append((ch, (x1 + x_off, y1, x2 + x_off, y2)))
        return words or None

    def build_from_words(words, allow_uniform=True):
        rec_char_seq = []
        rec_char_entry = []
        for ei, (ch, _) in enumerate(words):
            for c in ch:
                if c.isspace():
                    continue
                rec_char_seq.append(c)
                rec_char_entry.append(ei)
        if not rec_char_seq:
            return None, None
        pairs = _lcs_align(vl_chars, rec_char_seq)
        method = "lcs"
        if not pairs or len(pairs) < max(len(vl_chars), len(rec_char_seq)) * 0.5:
            if not allow_uniform:
                return None, None
            pairs = _uniform_positional_pairs(vl_chars, rec_char_seq)
            if not pairs:
                return None, None
            method = "uniform"

        def page_box_of_rec_index(ri):
            _, box = words[rec_char_entry[ri]]
            if vertical:
                return _unmap_box_vertical(box, cx0, cy0, rh)
            x1, y1, x2, y2 = box
            return (cx0 + x1, cy0 + y1, cx0 + x2, cy0 + y2)

        def box_of_rec_index(ri):
            # 均匀映射可能落在两个 rec 字之间；插值页面框坐标以得到不同字位。
            ri = max(0.0, min(float(ri), len(rec_char_entry) - 1.0))
            lo = int(ri)
            hi = min(lo + 1, len(rec_char_entry) - 1)
            before = page_box_of_rec_index(lo)
            if hi == lo:
                return before
            after = page_box_of_rec_index(hi)
            fraction = ri - lo
            return tuple(a + fraction * (b - a) for a, b in zip(before, after))

        items_ = _build_char_items(text, pairs, vl_chars, rec_char_seq, box_of_rec_index, vertical=vertical)
        return items_, (method, len(rec_char_seq), len(pairs))

    # 第一次：整条识别
    words = recognize_regions([(crop, 0)])
    result, info = build_from_words(words) if words else (None, None)
    if result:
        _log(f"[char-align] 行[{text[:10]}…] vl={len(vl_chars)} rec={info[1]} "
             f"对齐={info[2]} 方式={info[0]}")
        return result
    # 第二次：切段重识别（合并行/大小字混排）
    if len(vl_chars) >= 4:
        segs = _segment_crop(crop)
        if len(segs) > 1:
            _log(f"[char-align] 行[{text[:10]}…] 整条对齐失败，切段重识别 {len(segs)} 段")
            words = recognize_regions(segs)
            result, info = build_from_words(words) if words else (None, None)
            if result:
                _log(f"[char-align] 行[{text[:10]}…] vl={len(vl_chars)} rec={info[1]} "
                     f"对齐={info[2]} 方式={info[0]}(切段)")
                return result
    return None


def enrich_spotting_items(image_bytes, line_items, token=None, remote_url=None):
    """把 spotting 行级条目集合细化为字级条目集合。

    返回新列表（保持输入顺序；个别行对齐失败时该行原样保留行级框）；
    功能不可用（无本地 paddle、且无 token / 远程不可达）返回 None，
    调用方沿用行级结果。

    token: AI Studio 访问令牌（远程模式必需）；remote_url: PP-OCR 产线
    serving 端点，缺省取环境变量 MIKE_OCR_CHAR_ALIGN_REMOTE_URL。
    """
    if os.environ.get("MIKE_OCR_VL_CHAR_ALIGN", "1").strip() == "0":
        return None
    if not line_items:
        return None
    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        page_image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception as exc:
        _log(f"[char-align] 图像解码失败: {exc}")
        return None

    local_available = True
    try:
        _get_recognizer()
    except Exception as exc:  # paddleocr / paddlex / 模型 缺失
        _log(f"[char-align] 本地识别不可用: {exc}")
        local_available = False

    if local_available:
        return _enrich_lines(lambda item: _align_line(item, page_image), line_items)

    # 远程模式
    if os.environ.get("MIKE_OCR_VL_CHAR_ALIGN_REMOTE", "1").strip() == "0":
        return None
    token = (token or "").strip()
    remote_url = (
        remote_url
        or os.environ.get("MIKE_OCR_CHAR_ALIGN_REMOTE_URL", "").strip()
        or DEFAULT_REMOTE_URL
    )
    if not remote_url:
        return None
    if not token:
        _log("[char-align] 远程识别缺少 token，保持行级坐标")
        return None
    _log(f"[char-align] 远程逐字对齐: {len(line_items)} 行 -> {remote_url}")

    def remote_one(item):
        return _align_line_remote(item, page_image, token, remote_url)

    return _enrich_lines(remote_one, line_items, parallel=True)


def _enrich_lines(align_one, line_items, parallel=False):
    """逐行执行对齐；整页不可用时返回 None，否则返回条目列表。

    并行（远程）模式下，请求失败的行会在首轮结束后自动重试一轮，
    抵御偶发网络抖动/限流造成的整行回退。
    """
    def run(item):
        try:
            return align_one(item), False
        except urllib.error.HTTPError as exc:
            _log(f"[char-align] 行级请求失败: HTTP {exc.code} ({getattr(exc, 'reason', '')})")
            return None, True
        except Exception as exc:
            _log(f"[char-align] 行级细化异常: {type(exc).__name__}: {str(exc)[:160]}")
            return None, True

    def run_batch(batch):
        if parallel and len(batch) > 1:
            # 并发 6 时线上实测频繁触发 429 限流；压到 4 配合失败重试更稳
            workers = min(4, len(batch))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(run, batch))
        return [run(item) for item in batch]

    output = []
    char_count = 0
    line_count = 0
    request_failures = 0
    outcomes = run_batch(line_items)
    retried = []
    for item, (refined, failed) in zip(line_items, outcomes):
        if refined:
            output.extend(refined)
            char_count += len(refined)
        else:
            retried.append((item, failed))
    # 失败行统一重试一轮（网络类失败重试收益最大；对齐失败重试代价小）
    if retried and parallel:
        retry_items = [it for it, _ in retried]
        _log(f"[char-align] {len(retry_items)} 行未细化，重试一轮")
        retry_outcomes = run_batch(retry_items)
        for (item, failed), (refined, failed2) in zip(retried, retry_outcomes):
            if refined:
                output.extend(refined)
                char_count += len(refined)
            else:
                output.append(item)
                line_count += 1
                if failed2:
                    request_failures += 1
    else:
        for item, failed in retried:
            output.append(item)
            line_count += 1
            if failed:
                request_failures += 1
    mode = "远程" if parallel else "本地"
    _log(
        f"[char-align] {mode}完成: 字级 {char_count} 项, 行级回退 {line_count} 项"
        + (f", 请求失败 {request_failures} 行" if request_failures else ""),
    )
    if not char_count:
        return None
    return output
