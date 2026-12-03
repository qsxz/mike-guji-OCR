"""V7.7 PDF page transactions. Originals are never opened for writing.

All edits preserve PDF page content (including OCR text); previews alone rasterize.
"""
from __future__ import annotations
import base64
import copy
import math
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading

import fitz

MM = 72 / 25.4


def pages(spec, count):
    value = str(spec or '').strip()
    normalized = value.lower().replace(' ', '')
    if normalized in ('全部', '所有', '全部页码', '所有页码', 'all', '*'):
        return list(range(count))
    if normalized in ('奇数', '奇数页', 'odd'):
        return list(range(0, count, 2))
    if normalized in ('偶数', '偶数页', 'even'):
        return list(range(1, count, 2))
    value = value.replace('至', '-').replace('—', '-').replace('–', '-').replace('－', '-')
    result = []
    for part in re.split(r'[+＋,，、;；\s]+', value):
        if not part:
            continue
        if not re.fullmatch(r'\d+(?:-\d+)?', part):
            raise ValueError('页码格式示例：1+3+6-7；也可填写“全部页码、奇数页或偶数页”')
        ends = [int(n) for n in part.split('-')]
        if any(n < 1 or n > count for n in ends):
            raise ValueError(f'页码必须在1至{count}之间')
        seq = [ends[0]] if len(ends) == 1 else range(ends[0], ends[1] + (1 if ends[1] >= ends[0] else -1), 1 if ends[1] >= ends[0] else -1)
        for n in seq:
            if n - 1 in result:
                raise ValueError('页码不能重复')
            result.append(n - 1)
    if not result:
        raise ValueError('请填写页码')
    return result


def length(value, minimum=0):
    n = float(value)
    if not math.isfinite(n) or not minimum <= n <= 2000:
        raise ValueError(f'长度须在{minimum}至2000毫米之间')
    return n * MM


def _metadata(source, target):
    allowed = {'title','author','subject','keywords','creator','producer','creationDate','modDate','trapped'}
    target.set_metadata({k: v for k, v in (source.metadata or {}).items() if k in allowed and isinstance(v, str)})
    xml = source.get_xml_metadata()
    if xml:
        target.set_xml_metadata(xml)


def _rebuild(source, plan, foreign=None):
    """Copy page objects and reconstruct links/outlines after page-number edits."""
    result = fitz.open()
    sources = {'main': source, 'foreign': foreign}
    mappings = {}
    for new_index, item in enumerate(plan):
        if item['source'] != 'blank':
            mappings.setdefault((item['source'], item['page']), []).append(new_index)
    try:
        for index, item in enumerate(plan):
            if item['source'] == 'blank':
                dest = result.new_page(width=item['width'], height=item['height'])
                continue
            src = sources[item['source']]
            old = src[item['page']]
            result.insert_pdf(src, from_page=item['page'], to_page=item['page'], links=False,
                              annots=True, widgets=True, final=index == len(plan) - 1)
            dest = result[-1]
            crop = item.get('crop')
            if crop:
                if list(old.widgets() or []) or list(old.annots() or []):
                    raise ValueError('待拆分页含表单或批注，无法保证拆分后位置正确，请先使用不含批注的副本')
                dest.set_cropbox(fitz.Rect(crop))
        _metadata(source, result)
        rotations = [p.rotation for p in result]
        for p in result:
            p.set_rotation(0)
        for new_index, item in enumerate(plan):
            if item['source'] == 'blank':
                continue
            src = sources[item['source']]
            old, dest = src[item['page']], result[new_index]
            delta = dest.cropbox.tl - old.cropbox.tl
            visible = fitz.Rect(0, 0, dest.cropbox.width, dest.cropbox.height)
            for raw in old.get_links():
                link = {k: v for k, v in raw.items() if k not in ('xref', 'id')}
                link['from'] = fitz.Rect(link['from']) * old.derotation_matrix
                link['from'] += (-delta.x, -delta.y, -delta.x, -delta.y)
                link['from'] &= visible
                if link['from'].is_empty:
                    continue
                if link['kind'] == fitz.LINK_GOTO:
                    targets = mappings.get((item['source'], link.get('page', -1)))
                    if not targets:
                        continue
                    target = targets[0]
                    target_old = src[link['page']]
                    point = fitz.Point(link.get('to', (0, 0))) * target_old.derotation_matrix
                    # For split pages choose the segment containing the target.
                    for candidate in targets:
                        relative = result[candidate].cropbox.tl - target_old.cropbox.tl
                        r = fitz.Rect(relative.x, relative.y, relative.x + result[candidate].cropbox.width, relative.y + result[candidate].cropbox.height)
                        if point in r:
                            target = candidate
                            break
                    shift = result[target].cropbox.tl - target_old.cropbox.tl
                    link.update(page=target, to=point - shift)
                elif link['kind'] not in (fitz.LINK_URI, fitz.LINK_GOTOR, fitz.LINK_LAUNCH):
                    continue
                dest.insert_link(link)
        for i, angle in enumerate(rotations):
            result[i].set_rotation(angle)
        toc = []
        for row in source.get_toc():
            old_index = row[2] - 1
            targets = mappings.get(('main', old_index))
            if not targets:
                toc.append([row[0], row[1], -1])
            else:
                toc.append([row[0], row[1], targets[0] + 1])
        if toc:
            result.set_toc(toc)
        return result
    except Exception:
        result.close()
        raise


def _resize(doc, number, width, height):
    """Transform existing streams in PDF coordinates, without rasterizing OCR."""
    page = doc[number]
    if list(page.widgets() or []):
        raise ValueError('统一尺寸暂不支持含表单域的页面')
    annot_refs = []
    for annot in page.annots() or []:
        raise ValueError('统一尺寸暂不支持含批注外观的页面，以免批注错位')
    for link in page.get_links():
        if link.get('xref'):
            annot_refs.append(link['xref'])
    rotate = page.rotation_matrix
    old_width, old_height = page.rect.width, page.rect.height
    # PyMuPDF's transformation_matrix on a rotated cropped page normalizes
    # away the crop origin. Read it with rotation temporarily zero so PDF
    # content coordinates keep the real crop offset.
    page.set_rotation(0)
    old_transform = page.transformation_matrix
    factor = min(width / old_width, height / old_height)
    dx, dy = (width - old_width * factor) / 2, (height - old_height * factor) / 2
    display = rotate * fitz.Matrix(factor, factor) * fitz.Matrix(1, 0, 0, 1, dx, dy)
    matrix = old_transform * display * ~fitz.Matrix(1, 0, 0, -1, 0, height)
    raw_clip = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height) * ~old_transform
    refs = page.get_contents()
    if refs:
        content = b'\n'.join(doc.xref_stream(ref) for ref in refs)
        prefix = ('q\n' + ' '.join(format(n, '.12g') for n in matrix) + ' cm\n'
                  + f'{raw_clip.x0:.10f} {raw_clip.y0:.10f} {raw_clip.width:.10f} {raw_clip.height:.10f} re W n\n').encode('ascii')
        # Split/copied pages may share their content-stream objects. Give this
        # page a private stream so resizing another segment cannot transform
        # the already resized page a second time.
        stream_ref = doc.get_new_xref()
        doc.update_object(stream_ref, '<<>>')
        doc.update_stream(stream_ref, prefix + content + b'\nQ\n')
        page.set_contents(stream_ref)
    # Preserve link geometry; appearances were rejected above.
    for ref in annot_refs:
        typ, value = doc.xref_get_key(ref, 'Rect')
        if typ == 'array':
            nums = [float(n) for n in re.findall(r'[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?', value)]
            if len(nums) == 4:
                r = fitz.Rect(nums) * matrix
                doc.xref_set_key(ref, 'Rect', '[' + ' '.join(str(n) for n in r) + ']')
    page.set_rotation(0)
    page.set_mediabox(fitz.Rect(0, 0, width, height))
    return display


class Session:
    def __init__(self, name, size):
        self.lock = threading.RLock()
        self.folder = tempfile.TemporaryDirectory(prefix='MikeOCR-PDF-edit-')
        self.paths = {0: Path(self.folder.name) / 'source.pdf'}
        self.paths[0].touch()
        self.name = Path(str(name).replace('\\', '/')).name
        self.size, self.received = int(size), 0
        if self.size < 5 or self.size > 2 * 1024 ** 3:
            self.close()
            raise ValueError('PDF大小无效或超过2GB')
        self.revision = self.sequence = self.exported_revision = 0
        self.ready = False
        self.password, self.encrypted, self.permissions = '', False, -1

    def append(self, offset, data):
        with self.lock:
            content = base64.b64decode(data, validate=True)
            if self.ready or int(offset) != self.received or not content or len(content) > 2 * 1024 ** 2 or self.received + len(content) > self.size:
                raise ValueError('PDF分块数据顺序或长度无效')
            with self.paths[0].open('ab') as stream:
                stream.write(content)
            self.received += len(content)
            return self.received

    def finish(self, password=''):
        with self.lock:
            if self.received != self.size:
                raise ValueError('PDF尚未完整读取')
            with fitz.open(self.paths[0]) as doc:
                if not doc.is_pdf or not len(doc):
                    raise ValueError('不是有效PDF或没有页面')
                self.encrypted = bool(doc.needs_pass)
                auth = doc.authenticate(str(password)) if doc.needs_pass else 4
                if not auth:
                    raise ValueError('PDF已加密，请输入正确密码')
                if self.encrypted and not (auth & 4) and not (doc.permissions & fitz.PDF_PERM_MODIFY):
                    raise ValueError('该密码没有PDF编辑权限')
                self.password = str(password)
                self.permissions = -1 if auth & 4 else doc.permissions
                if doc.get_sigflags() > 0 or doc.xref_get_key(doc.pdf_catalog(), 'Perms')[0] not in ('null', 'none'):
                    raise ValueError('PDF含数字签名或文档权限结构，为保护签名不进行页面编辑')
                # Working revisions are private temp files. Export restores encryption.
                path = Path(self.folder.name) / 'working-0.pdf'
                doc.save(path, encryption=fitz.PDF_ENCRYPT_NONE)
            self.paths[0].unlink()
            self.paths[0] = path
            self.ready = True
            return self.info()

    def info(self):
        with self.lock, fitz.open(self.paths[self.revision]) as doc:
            return {'name': self.name, 'revision': self.revision, 'pages': len(doc),
                    'size': self.paths[self.revision].stat().st_size,
                    'modified': self.revision != 0, 'unsaved': self.revision != self.exported_revision}

    def read(self, revision, start, count):
        with self.lock:
            path = self.paths[int(revision)]
            start, count = int(start), int(count)
            if start < 0 or not 0 < count <= 4 * 1024 ** 2:
                raise ValueError('PDF读取范围无效')
            with path.open('rb') as stream:
                stream.seek(start)
                return base64.b64encode(stream.read(count)).decode('ascii')

    def preview(self, revision, number):
        with self.lock, fitz.open(self.paths[int(revision)]) as doc:
            number = max(1, min(int(number), len(doc)))
            page = doc[number - 1]
            scale = min(2, 1000 / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            return {'image': 'data:image/png;base64,' + base64.b64encode(pix.tobytes('png')).decode('ascii'),
                    'width_mm': page.rect.width / MM, 'height_mm': page.rect.height / MM,
                    'page': number, 'rotation': page.rotation}

    def apply(self, expected, request, foreign=None):
        with self.lock:
            if int(expected) != self.revision:
                raise ValueError('PDF已更新，请刷新后操作')
            action = request.get('action')
            doc = fitz.open(self.paths[self.revision])
            other = None
            try:
                total = len(doc)
                chosen = pages(request.get('pages', '全部'), total)
                mapping = list(range(1, total + 1))
                changed = set(chosen)
                clear_text = action in ('crop', 'split')
                if action == 'rotate':
                    angle = int(request.get('degrees', 90))
                    if angle not in (90, 180, 270):
                        raise ValueError('旋转角度应为90、180或270度')
                    for i in chosen:
                        doc[i].set_rotation((doc[i].rotation + angle) % 360)
                elif action == 'crop':
                    margins = [length(request.get(side, 0)) for side in ('left', 'top', 'right', 'bottom')]
                    if not any(margins):
                        return dict(self.info(), changed=False)
                    for i in chosen:
                        page = doc[i]
                        l, t, r, b = margins
                        bounds = page.rect
                        if bounds.width <= l + r + 2 or bounds.height <= t + b + 2:
                            raise ValueError(f'第{i+1}页裁剪边距过大')
                        clipped = fitz.Rect(l, t, bounds.width - r, bounds.height - b) * page.derotation_matrix
                        clipped += (page.cropbox.x0, page.cropbox.y0, page.cropbox.x0, page.cropbox.y0)
                        page.set_cropbox(clipped)
                elif action == 'resize':
                    width, height = length(request['width_mm'], 5), length(request['height_mm'], 5)
                    links, toc = [p.get_links() for p in doc], doc.get_toc(simple=False)
                    derotations = [p.derotation_matrix for p in doc]
                    transforms = {}
                    for i in chosen:
                        transforms[i] = _resize(doc, i, width, height)
                    rotations = [p.rotation for p in doc]
                    for p in doc:
                        p.set_rotation(0)
                    for i, old_links in enumerate(links):
                        page = doc[i]
                        for link in page.get_links():
                            page.delete_link(link)
                        for raw in old_links:
                            link = {k:v for k,v in raw.items() if k not in ('xref','id')}
                            link['from'] = fitz.Rect(link['from']) * derotations[i]
                            if i in transforms:
                                link['from'] = fitz.Rect(link['from']) * transforms[i]
                            if link['kind'] == fitz.LINK_GOTO:
                                link['to'] = fitz.Point(link.get('to', (0, 0))) * derotations[link['page']]
                                if link.get('page') in transforms:
                                    link['to'] *= transforms[link['page']]
                            page.insert_link(link)
                    for i, angle in enumerate(rotations):
                        doc[i].set_rotation(angle)
                    for row in toc:
                        if row[2] - 1 in transforms and len(row) > 3 and row[3].get('kind') == fitz.LINK_GOTO:
                            row[3]['to'] = fitz.Point(row[3].get('to', (0, 0))) * derotations[row[2]-1] * transforms[row[2] - 1]
                    if toc:
                        doc.set_toc(toc)
                elif action in ('delete', 'reorder', 'split', 'insert'):
                    plan = [{'source': 'main', 'page': i} for i in range(total)]
                    if action == 'delete':
                        if len(chosen) == total:
                            raise ValueError('不能删除全部页面，请至少保留一页')
                        plan = [p for p in plan if p['page'] not in chosen]
                    elif action == 'reorder':
                        if len(chosen) != total or set(chosen) != set(range(total)):
                            raise ValueError('调整次序必须恰好包含每个页码一次')
                        if chosen == list(range(total)):
                            return dict(self.info(), changed=False)
                        plan = [plan[i] for i in chosen]
                    elif action == 'insert':
                        source_mode = str(request.get('source_mode', 'file'))
                        if source_mode == 'blank':
                            width = length(request.get('blank_width_mm', 210), 5)
                            height = length(request.get('blank_height_mm', 297), 5)
                            count = int(request.get('blank_count', 1))
                            if count < 1 or count > 100:
                                raise ValueError('空白页数量须为1至100页')
                            inserts = [{'source': 'blank', 'width': width, 'height': height} for _ in range(count)]
                        else:
                            if source_mode == 'current':
                                other = fitz.open(self.paths[self.revision])
                            elif foreign is not None:
                                other = fitz.open(foreign.paths[foreign.revision])
                            else:
                                raise ValueError('请选择来源PDF或切换为当前打开的PDF')
                            selected = pages(request.get('source_pages', '全部'), len(other))
                            inserts = [{'source': 'foreign', 'page': i} for i in selected]
                        if request.get('at_page') is not None:
                            # Compatibility with the original single-page API.
                            targets = [int(request.get('at_page')) - 1]
                        else:
                            targets = chosen
                        if not targets or any(not 0 <= n < total for n in targets) or request.get('side', 'after') not in ('before', 'after'):
                            raise ValueError('插入目标页码无效')
                        selected_targets = set(targets)
                        base_plan = plan
                        plan = []
                        for index, original in enumerate(base_plan):
                            if index in selected_targets and request.get('side') == 'before':
                                plan.extend(inserts)
                            plan.append(original)
                            if index in selected_targets and request.get('side') == 'after':
                                plan.extend(inserts)
                    else:
                        axis = request.get('axis', 'vertical')
                        cuts = sorted(float(n) for n in request.get('cuts', [.5]))
                        if axis not in ('vertical', 'horizontal') or not 1 <= len(cuts) <= 3 or any(not math.isfinite(n) or n < .03 or n > .97 for n in cuts) or any(b - a < .03 for a, b in zip([0] + cuts, cuts + [1])):
                            raise ValueError('请设置1至3条有效切线，相邻切线至少间隔3%')
                        plan = []
                        for i in range(total):
                            if i not in chosen:
                                plan.append({'source': 'main', 'page': i})
                                continue
                            page = doc[i]
                            bounds = page.rect
                            parts = []
                            for lo, hi in zip([0] + cuts, cuts + [1]):
                                clip = fitz.Rect(bounds.width * lo, 0, bounds.width * hi, bounds.height) if axis == 'vertical' else fitz.Rect(0, bounds.height * lo, bounds.width, bounds.height * hi)
                                clip = clip * page.derotation_matrix
                                clip += (page.cropbox.x0, page.cropbox.y0, page.cropbox.x0, page.cropbox.y0)
                                parts.append({'source': 'main', 'page': i, 'crop': tuple(clip)})
                            plan.extend(reversed(parts) if axis == 'vertical' else parts)
                    rebuilt = _rebuild(doc, plan, other)
                    doc.close()
                    doc = rebuilt
                    mapping = [p['page'] + 1 if p['source'] == 'main' else None for p in plan]
                    if action in ('delete', 'reorder', 'insert'):
                        changed = set()
                else:
                    raise ValueError('未知PDF编辑操作')
                self.sequence += 1
                destination = Path(self.folder.name) / f'working-{self.sequence}.pdf'
                doc.save(destination, garbage=3, deflate=True)
                with fitz.open(destination) as check:
                    if not check.is_pdf or len(check) != len(mapping):
                        raise ValueError('PDF修改后校验失败，已保留上一版本')
                self.paths[self.sequence] = destination
                self.revision = self.sequence
                return dict(self.info(), changed=True, mapping=mapping,
                            geometry_changed=[i + 1 for i, old in enumerate(mapping) if old is not None and old - 1 in changed],
                            clear_text=clear_text)
            finally:
                doc.close()
                if other is not None:
                    other.close()

    def rollback(self, revision):
        with self.lock:
            if int(revision) not in self.paths:
                raise ValueError('上一PDF版本不可用')
            self.revision = int(revision)
            return self.info()

    def release(self, revision):
        with self.lock:
            revision = int(revision)
            if revision != self.revision and revision in self.paths:
                self.paths.pop(revision).unlink(missing_ok=True)

    def export(self, destination, fragment=None):
        with self.lock, fitz.open(self.paths[self.revision]) as current:
            doc = current
            if fragment is not None:
                selected = pages(fragment, len(current))
                doc = _rebuild(current, [{'source': 'main', 'page': i} for i in selected])
            try:
                settings = dict(garbage=3, deflate=True)
                if self.encrypted:
                    settings.update(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=self.password,
                                    owner_pw=secrets.token_hex(16), permissions=self.permissions)
                data = doc.tobytes(**settings)
                with fitz.open(stream=data, filetype='pdf') as checked:
                    if checked.needs_pass:
                        checked.authenticate(self.password)
                    if len(checked) != len(doc):
                        raise ValueError('导出PDF页数校验失败')
                target = Path(destination)
                if target.suffix.lower() != '.pdf':
                    raise ValueError('导出文件名须以.pdf结尾')
                # Never overwrite an existing file, including the original.
                with target.open('xb') as output:
                    try:
                        output.write(data)
                    except Exception:
                        target.unlink(missing_ok=True)
                        raise
                if fragment is None:
                    self.exported_revision = self.revision
                return {'path': str(target), 'pages': len(doc), 'revision': self.revision}
            finally:
                if doc is not current:
                    doc.close()

    def close(self):
        with self.lock:
            if Path(self.folder.name).resolve().parent != Path(tempfile.gettempdir()).resolve():
                raise RuntimeError('PDF临时目录位置异常，已停止清理')
            self.folder.cleanup()


class PdfEditors:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.RLock()

    def begin(self, name, size):
        with self.lock:
            token = secrets.token_hex(20)
            self.sessions[token] = Session(name, size)
            return token

    def get(self, token):
        with self.lock:
            if token not in self.sessions:
                raise ValueError('PDF编辑会话已结束，请重新打开')
            return self.sessions[token]

    def close(self, token=None):
        with self.lock:
            keys = list(self.sessions) if token is None else [token]
            for key in keys:
                session = self.sessions.pop(key, None)
                if session:
                    session.close()
