"""PDF·S（双层可搜索 PDF）文字层生成。

原实现内嵌在 batch_ocr/ocr_master/batch_processor.py；抽出为独立模块后，
「在线 OCR 模式」（未安装本地 OCR 组件）也能导出 PDF·S。
函数名与原实现保持一致，batch_processor 直接复用本模块。
"""
import os
import threading
from pathlib import Path

def _atomic_write_text(path, text, encoding='utf-8'):
    path_obj = Path(path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path_obj.with_name(f".{path_obj.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(str(tmp_path), 'w', encoding=encoding) as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(path_obj))
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
    return str(path_obj)



def _pdfs_clean_chars(text):
    """Return searchable characters without markdown/whitespace noise."""
    out = []
    for ch in str(text or ''):
        if ch.isspace():
            continue
        if ch in '#`*_[]()<>|':
            continue
        out.append(ch)
    return ''.join(out)


def _pdfs_mapped_blocks(blocks, page_rect, image_size):
    """Map OCR pixel/normalized bboxes to PDF page coordinates."""
    img_w, img_h = (image_size or (0, 0))
    if not img_w or not img_h:
        img_w, img_h = page_rect.width, page_rect.height
    sx = page_rect.width / float(img_w)
    sy = page_rect.height / float(img_h)
    mapped = []
    for block in blocks or []:
        text = (block.get('text') or '').strip()
        loc = block.get('location') or {}
        if not text or not loc:
            continue
        try:
            left = float(loc.get('left', 0))
            top = float(loc.get('top', 0))
            width = float(loc.get('width', 0))
            height = float(loc.get('height', 0))
        except Exception:
            continue
        if width <= 0 or height <= 0:
            continue
        if loc.get('normalized'):
            x0 = left / 1000.0 * page_rect.width
            y0 = top / 1000.0 * page_rect.height
            x1 = (left + width) / 1000.0 * page_rect.width
            y1 = (top + height) / 1000.0 * page_rect.height
        else:
            x0 = left * sx
            y0 = top * sy
            x1 = (left + width) * sx
            y1 = (top + height) * sy
        x0 = max(0, min(page_rect.width, x0))
        x1 = max(0, min(page_rect.width, x1))
        y0 = max(0, min(page_rect.height, y0))
        y1 = max(0, min(page_rect.height, y1))
        if x1 <= x0 or y1 <= y0:
            continue
        mapped.append({'text': text, 'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1,
                       'w': x1 - x0, 'h': y1 - y0})
    return mapped


def _pdfs_has_cjk_page(mapped_blocks):
    total = sum(len(_pdfs_clean_chars(b.get('text', ''))) for b in mapped_blocks or [])
    cjk = 0
    for b in mapped_blocks or []:
        for ch in str(b.get('text', '')):
            o = ord(ch)
            if 0x4E00 <= o <= 0x9FFF:
                cjk += 1
    return total > 0 and cjk >= max(4, total * 0.45)


def _pdfs_is_vertical_page(mapped_blocks):
    if not mapped_blocks:
        return False
    # Individual CJK glyph boxes are often only slightly taller than wide.
    # A 1.15 cutoff misses those pages and leaves every glyph as a separate
    # horizontal text object, which Word then pastes as one character per line.
    tall = sum(1 for b in mapped_blocks if b['h'] >= b['w'] * 1.05)
    cjk_chars = sum(sum(1 for ch in b['text'] if '\u4e00' <= ch <= '\u9fff') for b in mapped_blocks)
    total_chars = sum(len(_pdfs_clean_chars(b['text'])) for b in mapped_blocks)
    return tall >= max(1, len(mapped_blocks) * 0.45) and cjk_chars >= max(4, total_chars * 0.5)


def _pdfs_base_column_width(mapped_blocks):
    """Estimate a baseline vertical column width from OCR blocks."""
    widths = sorted(b['w'] for b in mapped_blocks if b['w'] > 3 and b['h'] > 20)
    if not widths:
        return 14.0
    # Use lower-quartile width so multi-column paragraph bboxes do not dominate.
    idx = max(0, min(len(widths) - 1, len(widths) // 4))
    base = widths[idx]
    # Clamp to a realistic hidden text column width in PDF points.
    return max(7.0, min(base, 28.0))


def _pdfs_split_block_to_items(block, page_vertical, base_col_width, force_single_column=False):
    """Split one OCR bbox into geometry items for PDF-S layout.

    VL1.6 often returns paragraph-level block_bbox.  For vertical ancient-book pages,
    estimate columns by bbox width and character count, exposing per-character
    target centres; the writer later recombines each column into one PDF text run.
    """
    text = block.get('text') or ''
    chars = _pdfs_clean_chars(text)
    x0, y0, x1, y1 = block['x0'], block['y0'], block['x1'], block['y1']
    w, h = block['w'], block['h']
    items = []
    is_vertical = page_vertical or (h >= w * 1.2 and len(chars) >= 4)
    if is_vertical and chars:
        by_width = 1 if force_single_column else max(1, int(round(w / max(base_col_width, 1.0))))
        by_chars = 1 if force_single_column else max(1, int(round((len(chars) * max(base_col_width, 8.0)) / max(h, 1.0))))
        ncols = max(by_width, by_chars)
        ncols = max(1, min(ncols, len(chars), 80))
        col_w = w / ncols
        chars_per_col = int((len(chars) + ncols - 1) / ncols)
        for ci in range(ncols):
            seg = chars[ci * chars_per_col:(ci + 1) * chars_per_col]
            if not seg:
                continue
            # Ancient-book reading order: columns from right to left.
            cx1 = x1 - ci * col_w
            cx0 = cx1 - col_w
            step = h / max(len(seg), 1)
            # Size invisible PDF-S glyphs to the OCR cell instead of the old 9pt cap.
            # This enlarges PDF viewer selection/highlight boxes without moving their
            # OCR-derived baseline/origin or changing the underlying coordinates.
            fontsize = max(5.0, min(24.0, col_w * 0.88, step * 0.82))
            # Character origins are derived later from each OCR-cell center.

            for j, ch in enumerate(seg):
                # Keep the visual OCR-cell center. The PDF writer derives the actual
                # baseline point from this center plus embedded-font metrics. This is
                # necessary for a genuine vertical text matrix: reusing a horizontal
                # baseline lets PDF viewers regroup same-height chars across columns.
                cell_cx = cx0 + col_w * 0.5
                cell_y0 = y0 + j * step
                cell_y1 = y0 + (j + 1) * step
                cell_cy = (cell_y0 + cell_y1) * 0.5
                items.append((
                    'char', ch, cell_cx, cell_cy, fontsize,
                    cx0, cell_y0, cx1, cell_y1,
                ))
        return items

    # Horizontal / non-vertical fallback: split by existing lines if possible.
    lines = [ln.strip() for ln in str(text).splitlines() if ln.strip()]
    if not lines:
        lines = [text.strip()] if text.strip() else []
    if lines:
        line_h = h / max(len(lines), 1)
        fontsize = max(6.0, min(22.0, line_h * 0.82))
        for i, ln in enumerate(lines):
            ly0 = y0 + i * line_h
            ly1 = y0 + (i + 1) * line_h
            items.append(('box', ln, x0, ly0, x1, ly1, fontsize))
    return items

def _pdfs_group_vertical_char_items(items, block):
    """Keep every vertical OCR column as one logical PDF text run.

    The splitter still exposes per-character target centres for regression tests and
    coordinate calculations. Before writing the PDF, contiguous characters with the
    same column X are recombined. This prevents PDF viewers from pairing characters
    from adjacent columns into horizontal two-character rows.
    """
    grouped = []
    run = []
    run_x = None

    def flush_run():
        nonlocal run, run_x
        if not run:
            return
        text = ''.join(item[1] for item in run)
        fontsize = min(float(item[4]) for item in run)
        grouped.append((
            'vcol',
            text,
            float(run_x),
            float(block['y0']),
            float(block['y1']),
            fontsize,
        ))
        run = []
        run_x = None

    for item in items or []:
        if item[0] != 'char':
            flush_run()
            grouped.append(item)
            continue
        item_x = float(item[2])
        if run and abs(item_x - float(run_x)) > 0.01:
            flush_run()
        if not run:
            run_x = item_x
        run.append(item)
    flush_run()
    return grouped


def _pdfs_group_vertical_page_chars(items):
    """Group glyph boxes from the whole page into right-to-left text columns."""
    from statistics import median

    glyphs = []
    for rect, text in items or []:
        text = str(text or '')
        if not text or rect is None or rect.is_empty:
            continue
        glyphs.append((rect, text, (rect.x0 + rect.x1) * 0.5))
    if not glyphs:
        return []

    average_width = median(rect.width for rect, _, _ in glyphs if rect.width > 0) if glyphs else 1.0
    tolerance = max(1.5, average_width * 0.65)
    clusters = []
    for rect, text, center_x in sorted(glyphs, key=lambda item: (-item[2], item[0].y0)):
        best = None
        best_distance = float('inf')
        for cluster in clusters:
            distance = abs(center_x - cluster['center_x'])
            if distance <= tolerance and distance < best_distance:
                best = cluster
                best_distance = distance
        if best is None:
            best = {'center_x': center_x, 'glyphs': []}
            clusters.append(best)
        best['glyphs'].append((rect, text))
        best['center_x'] = median(
            [(glyph_rect.x0 + glyph_rect.x1) * 0.5 for glyph_rect, _ in best['glyphs']]
        )

    clusters.sort(key=lambda cluster: -cluster['center_x'])
    output = []
    for cluster in clusters:
        output.append(sorted(cluster['glyphs'], key=lambda item: (item[0].y0, item[0].x0)))
    return output


def _pdfs_insert_vertical_text_run(page, items, font):
    """Write a whole vertical column as one searchable run while retaining glyph boxes."""
    import re
    from statistics import median
    import fitz

    chars = []
    for rect, value in items or []:
        value = str(value or '')
        if not value:
            continue
        step = rect.height / len(value)
        for index, char in enumerate(value):
            char_rect = fitz.Rect(
                rect.x0, rect.y0 + index * step,
                rect.x1, rect.y0 + (index + 1) * step,
            )
            chars.append((char_rect, char))
    if not chars:
        return 0, [], ''

    text = ''.join(char for _, char in chars)
    font_size = max(2.0, median(rect.height for rect, _ in chars))
    box_width = max(1.0, median(rect.width for rect, _ in chars))
    font_height = font.ascender - font.descender
    cross_scale = box_width / max(font_size * font_height, 0.01)
    center_x = median((rect.x0 + rect.x1) * 0.5 for rect, _ in chars)
    origin_x = center_x - (font.ascender + font.descender) * font_size * cross_scale * 0.5

    page.insert_font(fontname='OCRFlow', fontbuffer=font.buffer)
    before_xrefs = set(page.get_contents() or [])
    actual_y = chars[0][0].y0
    safe_y = min(max(actual_y, font_size), page.rect.height - font_size)
    page.insert_text(
        (origin_x, safe_y), text,
        fontname='OCRFlow', fontsize=font_size,
        render_mode=3, rotate=270,
    )
    new_xrefs = [xref for xref in page.get_contents() or [] if xref not in before_xrefs]
    rotation_matrix = b'0 -1 1 0 0 0 cm'
    text_streams = [
        (xref, page.parent.xref_stream(xref)) for xref in new_xrefs
        if rotation_matrix in (page.parent.xref_stream(xref) or b'')
    ]
    if len(text_streams) != 1:
        raise RuntimeError('连续竖排文字的旋转矩阵缺失')
    xref, stream = text_streams[0]
    translation = (1 - cross_scale) * origin_x
    replacement = f'0 -1 {cross_scale:.8f} 0 {translation:.8f} 0 cm'.encode('ascii')
    stream = stream.replace(rotation_matrix, replacement, 1)

    if safe_y != actual_y:
        text_matrix = re.search(rb'1 0 0 1 ([+-]?[0-9.]+) ([+-]?[0-9.]+) Tm', stream)
        if not text_matrix:
            raise RuntimeError('连续竖排文字的定位矩阵缺失')
        corrected = f'1 0 0 1 {actual_y - page.rect.height:.8f} '.encode('ascii')
        stream = (
            stream[:text_matrix.start()] + corrected + text_matrix.group(2)
            + b' Tm' + stream[text_matrix.end():]
        )

    match = re.search(rb'\[<([0-9A-Fa-f]+)>\]TJ', stream)
    if match and len(match.group(1)) == len(chars) * 4:
        codes = [match.group(1)[index * 4:(index + 1) * 4] for index in range(len(chars))]
        natural_widths = font.char_lengths(text, fontsize=font_size)
        pieces = []
        for index, code in enumerate(codes):
            pieces.append(b'<' + code + b'>')
            if index + 1 < len(chars):
                desired_advance = chars[index + 1][0].y0 - chars[index][0].y0
                if desired_advance > 0:
                    adjustment = (natural_widths[index] - desired_advance) * 1000 / font_size
                    pieces.append(f'{adjustment:.3f}'.encode('ascii'))
        stream = stream[:match.start()] + b'[' + b' '.join(pieces) + b']TJ' + stream[match.end():]

    page.parent.update_stream(xref, stream)
    return len(chars), new_xrefs, text


def _pdfs_insert_fallback_item(page, item, font_measure, base_col_width=14.0):
    """Retry a failed OCR block with tiny text placed inside its own OCR geometry."""
    import fitz

    def insert_vertical_char(character, center_x, center_y, width, height, suggested_size):
        width = max(float(width or 0), 0.25)
        height = max(float(height or 0), 0.25)
        fontsize = min(2.0, max(0.25, float(suggested_size or 1.0) * 0.35), width * 0.55, height * 0.55)
        try:
            advance = float(font_measure.text_length(character, fontsize=fontsize))
        except Exception:
            advance = fontsize
        metric_mid = (float(font_measure.ascender) + float(font_measure.descender)) * fontsize * 0.5
        visible_center = fitz.Point(float(center_x), float(center_y))
        content_center = visible_center * page.derotation_matrix if page.rotation else visible_center
        rotation = (270 + int(page.rotation or 0)) % 360
        if rotation == 0:
            offset_x, offset_y = advance * 0.5, -metric_mid
        elif rotation == 90:
            offset_x, offset_y = -metric_mid, -advance * 0.5
        elif rotation == 180:
            offset_x, offset_y = -advance * 0.5, -metric_mid
        else:
            offset_x, offset_y = metric_mid, advance * 0.5
        point = fitz.Point(content_center.x - offset_x, content_center.y - offset_y)
        page.insert_text(
            point, character, fontname='mikecjk', fontsize=fontsize,
            render_mode=3, rotate=rotation, overlay=True,
        )

    kind = item[0]
    if kind == 'vcol':
        _, text, center_x, top, bottom, suggested_size = item
        step = max((float(bottom) - float(top)) / max(len(text), 1), 0.25)
        for index, character in enumerate(str(text)):
            insert_vertical_char(
                character, center_x, float(top) + step * (index + 0.5),
                base_col_width, step, suggested_size,
            )
        return len(str(text))
    if kind == 'char':
        _, character, center_x, center_y, suggested_size = item[:5]
        if len(item) >= 9:
            width = float(item[7]) - float(item[5])
            height = float(item[8]) - float(item[6])
        else:
            width, height = base_col_width, base_col_width
        insert_vertical_char(character, center_x, center_y, width, height, suggested_size)
        return 1
    if kind == 'box':
        _, text, x0, y0, x1, y1, suggested_size = item
        rect = fitz.Rect(float(x0), float(y0), float(x1), float(y1))
        if page.rotation:
            corners = [
                fitz.Point(rect.x0, rect.y0) * page.derotation_matrix,
                fitz.Point(rect.x1, rect.y0) * page.derotation_matrix,
                fitz.Point(rect.x0, rect.y1) * page.derotation_matrix,
                fitz.Point(rect.x1, rect.y1) * page.derotation_matrix,
            ]
            rect = fitz.Rect(
                min(point.x for point in corners), min(point.y for point in corners),
                max(point.x for point in corners), max(point.y for point in corners),
            )
        text = str(text or '')
        if not text:
            return
        try:
            unit_width = float(font_measure.text_length(text, fontsize=1.0))
        except Exception:
            unit_width = float(max(len(text), 1))
        width_fit = max(rect.width - 0.1, 0.1) / max(unit_width, 0.1)
        height_fit = max(rect.height * 0.45, 0.25)
        fontsize = min(1.8, max(0.25, float(suggested_size or 1.0) * 0.25), width_fit * 0.85, height_fit)
        fontsize = max(0.25, fontsize)
        point = fitz.Point(
            min(max(rect.x0 + 0.05, 0.05), max(page.rect.width - 0.1, 0.05)),
            min(max(rect.y0 + fontsize, fontsize), max(page.rect.height - 0.05, fontsize)),
        )
        page.insert_text(
            point, text, fontname='mikecjk', fontsize=fontsize,
            render_mode=3, overlay=True,
        )
        return len(_pdfs_clean_chars(text))
    raise RuntimeError(f'不支持的PDF文字块类型：{kind}')


def _pdfs_fallback_character_items(item, base_col_width=14.0):
    """Expand an OCR item into tiny per-character retry cells."""
    kind = item[0]
    if kind == 'char':
        return [item]
    if kind == 'vcol':
        _, text, center_x, top, bottom, fontsize = item
        chars = list(str(text or ''))
        step = max((float(bottom) - float(top)) / max(len(chars), 1), 0.25)
        width = max(float(base_col_width or 0), 0.25)
        return [
            ('char', character, center_x, float(top) + step * (index + 0.5), fontsize,
             center_x - width / 2, float(top) + step * index,
             center_x + width / 2, float(top) + step * (index + 1))
            for index, character in enumerate(chars)
        ]
    if kind == 'box':
        _, text, x0, y0, x1, y1, fontsize = item
        chars = list(_pdfs_clean_chars(text))
        cell_width = max((float(x1) - float(x0)) / max(len(chars), 1), 0.25)
        return [
            ('box', character, float(x0) + index * cell_width, y0,
             float(x0) + (index + 1) * cell_width, y1, fontsize)
            for index, character in enumerate(chars)
        ]
    return []


def _pdfs_mark_vertical_text_groups(page, original_content_xrefs, groups):
    """Mark each vertical OCR column with its logical ActualText copy string."""
    document = page.parent
    original_xrefs = list(original_content_xrefs or [])
    current_xrefs = list(page.get_contents() or [])
    original_set = set(original_xrefs)
    ocr_xrefs = [xref for xref in current_xrefs if xref not in original_set]
    normalized_groups = []
    covered_xrefs = set()
    for group_xrefs, actual_text in groups or []:
        group_xrefs = [xref for xref in group_xrefs if xref in ocr_xrefs]
        actual_text = str(actual_text or '')
        if not group_xrefs or not actual_text or any(xref in covered_xrefs for xref in group_xrefs):
            continue
        covered_xrefs.update(group_xrefs)
        normalized_groups.append((group_xrefs, actual_text))
    if not normalized_groups or covered_xrefs != set(ocr_xrefs):
        return 0

    marked_stream = bytearray()
    for mcid, (group_xrefs, actual_text) in enumerate(normalized_groups):
        actual_hex = actual_text.encode('utf-16-be').hex().upper()
        marked_stream.extend(
            f'/Span << /MCID {mcid} /ActualText <FEFF{actual_hex}> >> BDC\n'.encode('ascii')
        )
        for xref in group_xrefs:
            marked_stream.extend(document.xref_stream(xref) or b'')
            marked_stream.extend(b'\n')
        marked_stream.extend(b'EMC\n')

    marked_xref = document.get_new_xref()
    document.update_object(marked_xref, '<<>>')
    document.update_stream(marked_xref, bytes(marked_stream))
    content_refs = '[' + ' '.join(
        [*(f'{xref} 0 R' for xref in original_xrefs), f'{marked_xref} 0 R']
    ) + ']'
    document.xref_set_key(page.xref, 'Contents', content_refs)
    return len(normalized_groups)


def _pdfs_attach_text_structure_tree(document, pages):
    """Expose OCR columns as logical PDF paragraphs for copy/paste consumers."""
    normalized_pages = []
    for page, group_count in pages or []:
        try:
            group_count = int(group_count)
        except (TypeError, ValueError):
            continue
        if page is not None and group_count > 0:
            normalized_pages.append((page, group_count))
    if not document or not normalized_pages:
        return False

    catalog_xref = document.pdf_catalog()
    existing_tree_type, _ = document.xref_get_key(catalog_xref, 'StructTreeRoot')
    if existing_tree_type not in ('null', 'none'):
        return False

    next_parent_key = len(document)
    for page_index in range(len(document)):
        page_xref = document[page_index].xref
        value_type, value = document.xref_get_key(page_xref, 'StructParents')
        if value_type == 'int':
            try:
                next_parent_key = max(next_parent_key, int(value) + 1)
            except (TypeError, ValueError):
                pass

    root_xref = document.get_new_xref()
    document_elem_xref = document.get_new_xref()
    parent_tree_xref = document.get_new_xref()
    page_elem_xrefs = []
    parent_tree_nums = []

    for page_offset, (page, group_count) in enumerate(normalized_pages):
        struct_parent_key = next_parent_key + page_offset
        document.xref_set_key(page.xref, 'StructParents', str(struct_parent_key))
        document.xref_set_key(page.xref, 'Tabs', '/S')
        group_elem_xrefs = []
        for mcid in range(group_count):
            elem_xref = document.get_new_xref()
            group_elem_xrefs.append(elem_xref)
            page_elem_xrefs.append(elem_xref)
            document.update_object(
                elem_xref,
                f'<< /Type /StructElem /S /P /P {document_elem_xref} 0 R '
                f'/Pg {page.xref} 0 R /K << /Type /MCR /Pg {page.xref} 0 R '
                f'/MCID {mcid} >> >>',
            )
        group_refs = ' '.join(f'{xref} 0 R' for xref in group_elem_xrefs)
        parent_tree_nums.append(f'{struct_parent_key} [{group_refs}]')

    page_kids = '[' + ' '.join(f'{xref} 0 R' for xref in page_elem_xrefs) + ']'
    document.update_object(
        document_elem_xref,
        f'<< /Type /StructElem /S /Document /P {root_xref} 0 R /K {page_kids} >>',
    )
    document.update_object(
        parent_tree_xref,
        f"<< /Nums [{' '.join(parent_tree_nums)}] >>",
    )
    document.update_object(
        root_xref,
        f'<< /Type /StructTreeRoot /K {document_elem_xref} 0 R '
        f'/ParentTree {parent_tree_xref} 0 R '
        f'/ParentTreeNextKey {next_parent_key + len(normalized_pages)} >>',
    )
    document.xref_set_key(catalog_xref, 'StructTreeRoot', f'{root_xref} 0 R')
    document.xref_set_key(catalog_xref, 'MarkInfo', '<< /Marked true >>')
    document.xref_set_key(catalog_xref, 'Lang', '(zh-CN)')
    return True


def _generate_dual_pdf(pdf_path, page_texts, page_blocks=None, output_path=None, error_detail=None):
    """Generate searchable PDF using real OCR block coordinates.

    The old implementation inserted the whole page text into one large textbox,
    which makes the hidden text layer badly misaligned for vertical ancient-book
    pages.  Now we only generate PDF-S when OCR block coordinates are available.
    """
    if not page_blocks:
        try:
            import sys
            print(f"[双层PDF] 跳过 {Path(pdf_path).name}: 无OCR坐标，避免生成错位文字层", file=sys.stderr, flush=True)
        except Exception:
            pass
        return False
    doc = None
    tmp_dual_path = None
    try:
        import fitz
        doc = fitz.open(pdf_path)
        inserted = 0
        tagged_ocr_pages = []

        windows_fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
        font_candidates = [
            windows_fonts / 'simsun.ttc',
            windows_fonts / 'mingliu.ttc',
            windows_fonts / 'msjh.ttc',
            windows_fonts / 'msyh.ttc',
            windows_fonts / 'simfang.ttf',
            windows_fonts / 'simkai.ttf',
        ]
        font_path = next((path for path in font_candidates if path.exists()), None)
        if font_path is None:
            raise RuntimeError('未找到可嵌入的 Windows 中文字体，已停止生成以避免乱码文字层')
        # Use the same embedded font for width measurements.  Horizontal OCR boxes
        # often contain complete lines; after V3.5.13 raised the hidden-text size,
        # line-height-only sizing could make those lines wrap and make PyMuPDF write
        # nothing.  Exact font metrics let us preserve the largest size that fits.
        font_measure = fitz.Font(fontfile=str(font_path))
        for pn_key, info in (page_blocks or {}).items():
            try:
                pn = int(pn_key)
            except Exception:
                continue
            if pn < 1 or pn > len(doc):
                continue
            engine = ''
            text_orientation = ''
            if isinstance(info, dict):
                blocks = info.get('blocks') or []
                image_size = info.get('image_size')
                engine = info.get('engine') or ''
                text_orientation = str(
                    info.get('text_orientation') or info.get('textOrientation') or ''
                ).lower()
            else:
                blocks = info or []
                image_size = None
            if not blocks:
                continue
            page = doc[pn - 1]
            page.insert_font(fontname='mikecjk', fontfile=str(font_path))
            page_rect = page.rect
            mapped_blocks = _pdfs_mapped_blocks(blocks, page_rect, image_size)
            if not mapped_blocks:
                continue
            page_vertical = _pdfs_is_vertical_page(mapped_blocks)
            if text_orientation in ('vertical', 'vert', 'v', '竖排', '竖列'):
                page_vertical = True
            elif text_orientation in ('horizontal', 'horiz', 'h', '横排', '横列'):
                page_vertical = False
            base_col_width = _pdfs_base_column_width(mapped_blocks)
            original_content_xrefs = list(page.get_contents() or [])
            page_vertical_chars = []
            page_vertical_text_groups = []
            fallback_candidates = []
            for block in mapped_blocks:
                block_items = _pdfs_split_block_to_items(
                    block,
                    page_vertical,
                    base_col_width,
                    force_single_column=(engine == 'ppocr_v6_local'),
                )
                for item in block_items:
                    fallback_candidates.extend(
                        _pdfs_fallback_character_items(item, base_col_width)
                    )
                    try:
                        if item[0] == 'vcol':
                            _, txt, cell_cx, col_y0, col_y1, fontsize = item
                            if page_vertical and page.rotation == 0:
                                half_width = max(float(base_col_width), 0.25) * 0.5
                                page_vertical_chars.append((
                                    fitz.Rect(
                                        float(cell_cx) - half_width, float(col_y0),
                                        float(cell_cx) + half_width, float(col_y1),
                                    ),
                                    txt,
                                ))
                                continue
                            char_count = max(len(txt), 1)
                            step = max((float(col_y1) - float(col_y0)) / char_count, 1.0)
                            target_advance = max(float(col_y1) - float(col_y0), 1.0)
                            try:
                                unit_advance = float(font_measure.text_length(txt, fontsize=1.0))
                            except Exception:
                                unit_advance = float(char_count)
                            unit_advance = max(unit_advance, 0.01)
                            # Fit one logical vertical text run to the OCR column height.
                            # This keeps the PDF logical line intact instead of exposing
                            # isolated glyph objects that viewers regroup across columns.
                            fontsize = max(1.5, min(96.0, target_advance / unit_advance))
                            visual_center = fitz.Point(cell_cx, float(col_y0) + step * 0.5)
                            content_center = (
                                visual_center * page.derotation_matrix
                                if page.rotation else visual_center
                            )
                            vertical_rotation = (270 + int(page.rotation or 0)) % 360
                            try:
                                raw_advance = float(font_measure.text_length(txt, fontsize=fontsize))
                            except Exception:
                                raw_advance = float(fontsize) * max(len(txt), 1)
                            raw_advance = max(raw_advance, 0.01)
                            try:
                                first_advance = float(font_measure.text_length(txt[:1], fontsize=fontsize))
                            except Exception:
                                first_advance = raw_advance / char_count
                            first_advance = max(first_advance, 0.01)
                            target_advance = max(float(col_y1) - float(col_y0), 1.0)
                            stretch = target_advance / raw_advance
                            metric_mid = (
                                (float(font_measure.ascender) + float(font_measure.descender))
                                * float(fontsize) * 0.5
                            )
                            # One PDF text run per OCR column preserves the logical
                            # top-to-bottom line. Scale only along the text baseline so
                            # each glyph centre still lands in its OCR character cell.
                            if vertical_rotation == 0:
                                offset_x, offset_y = first_advance * 0.5, -metric_mid
                                stretch_matrix = fitz.Matrix(stretch, 1.0)
                            elif vertical_rotation == 90:
                                offset_x, offset_y = -metric_mid, -first_advance * 0.5
                                stretch_matrix = fitz.Matrix(stretch, 1.0)
                            elif vertical_rotation == 180:
                                offset_x, offset_y = -first_advance * 0.5, -metric_mid
                                stretch_matrix = fitz.Matrix(stretch, 1.0)
                            else:  # 270
                                offset_x, offset_y = metric_mid, first_advance * 0.5
                                stretch_matrix = fitz.Matrix(stretch, 1.0)
                            point = fitz.Point(
                                content_center.x - offset_x,
                                content_center.y - offset_y,
                            )
                            page.insert_text(
                                point,
                                txt,
                                fontname='mikecjk',
                                fontsize=fontsize,
                                render_mode=3,
                                rotate=vertical_rotation,
                                morph=(point, stretch_matrix),
                                overlay=True,
                            )
                            inserted += 1
                        elif item[0] == 'char':
                            _, ch, cell_cx, cell_cy, fontsize = item[:5]
                            if page_vertical and page.rotation == 0:
                                if len(item) >= 9:
                                    char_rect = fitz.Rect(item[5], item[6], item[7], item[8])
                                else:
                                    half_width = max(float(base_col_width), 0.25) * 0.5
                                    half_height = max(float(fontsize), 0.25) * 0.5
                                    char_rect = fitz.Rect(
                                        float(cell_cx) - half_width,
                                        float(cell_cy) - half_height,
                                        float(cell_cx) + half_width,
                                        float(cell_cy) + half_height,
                                    )
                                page_vertical_chars.append((char_rect, ch))
                                continue
                            # A true vertical PDF text layer needs a top-to-bottom text
                            # direction vector. Work from the OCR-cell center in visible
                            # page coordinates, then map back into unrotated PDF content
                            # coordinates and compensate for the page's own rotation.
                            visual_center = fitz.Point(cell_cx, cell_cy)
                            content_center = (
                                visual_center * page.derotation_matrix
                                if page.rotation else visual_center
                            )
                            vertical_rotation = (270 + int(page.rotation or 0)) % 360
                            try:
                                advance = float(font_measure.text_length(ch, fontsize=fontsize))
                            except Exception:
                                advance = float(fontsize)
                            metric_mid = (
                                (float(font_measure.ascender) + float(font_measure.descender))
                                * float(fontsize) * 0.5
                            )
                            # PyMuPDF insert_text() takes a baseline/origin rather than a
                            # bbox center. The center offset differs for each rotation.
                            # These metric-based offsets keep the hidden character bbox
                            # centered on the original OCR cell for 0/90/180/270 pages.
                            if vertical_rotation == 0:
                                offset_x, offset_y = advance * 0.5, -metric_mid
                            elif vertical_rotation == 90:
                                offset_x, offset_y = -metric_mid, -advance * 0.5
                            elif vertical_rotation == 180:
                                offset_x, offset_y = -advance * 0.5, -metric_mid
                            else:  # 270
                                offset_x, offset_y = metric_mid, advance * 0.5
                            point = fitz.Point(
                                content_center.x - offset_x,
                                content_center.y - offset_y,
                            )
                            page.insert_text(
                                point,
                                ch,
                                fontname='mikecjk',
                                fontsize=fontsize,
                                render_mode=3,
                                rotate=vertical_rotation,
                                overlay=True,
                            )
                            inserted += 1
                        else:
                            _, txt, x0, y0, x1, y1, fontsize = item
                            box_content_before = set(page.get_contents() or [])
                            r = fitz.Rect(x0, y0, x1, y1)
                            if page.rotation:
                                corners = [
                                    fitz.Point(r.x0, r.y0) * page.derotation_matrix,
                                    fitz.Point(r.x1, r.y0) * page.derotation_matrix,
                                    fitz.Point(r.x0, r.y1) * page.derotation_matrix,
                                    fitz.Point(r.x1, r.y1) * page.derotation_matrix,
                                ]
                                r = fitz.Rect(
                                    min(point.x for point in corners),
                                    min(point.y for point in corners),
                                    max(point.x for point in corners),
                                    max(point.y for point in corners),
                                )
                            target_fontsize = float(fontsize)
                            try:
                                text_width = float(font_measure.text_length(txt, fontsize=target_fontsize))
                            except Exception:
                                text_width = 0.0
                            # Keep a small horizontal safety margin so one long OCR
                            # line does not wrap to a second line inside a one-line box.
                            if text_width > 0 and r.width > 1:
                                fit_ratio = max(r.width - 1.0, 1.0) / text_width
                                target_fontsize = min(target_fontsize, target_fontsize * fit_ratio * 0.96)
                            target_fontsize = max(1.5, target_fontsize)

                            written = False
                            attempted_sizes = set()
                            # insert_textbox() returns a negative value when the text
                            # does not fit.  In that case PyMuPDF performs no write, so
                            # it is safe to retry at a smaller size in the same box.
                            for scale in (1.0, 0.94, 0.88, 0.82, 0.76, 0.70, 0.64, 0.58, 0.52, 0.46, 0.40):
                                attempt_size = max(1.5, target_fontsize * scale)
                                size_key = round(attempt_size, 3)
                                if size_key in attempted_sizes:
                                    continue
                                attempted_sizes.add(size_key)
                                remaining = page.insert_textbox(
                                    r,
                                    txt,
                                    fontname='mikecjk',
                                    fontsize=attempt_size,
                                    render_mode=3,
                                    overlay=True,
                                )
                                if remaining >= -0.01:
                                    inserted += 1
                                    written = True
                                    break
                            if not written:
                                raise RuntimeError(
                                    f'隐藏文字无法写入OCR框（{r.width:.1f}×{r.height:.1f}pt）：{txt[:24]}'
                                )
                            if page_vertical and page.rotation == 0:
                                box_xrefs = [
                                    xref for xref in page.get_contents() or []
                                    if xref not in box_content_before
                                ]
                                if box_xrefs:
                                    page_vertical_text_groups.append((box_xrefs, txt))
                    except Exception as item_error:
                        try:
                            # A narrow/short OCR box can reject the normal font size.
                            # Retry at a smaller size in the same detected box so the
                            # text layer keeps the character at its OCR-derived location.
                            fallback_content_before = set(page.get_contents() or [])
                            inserted += _pdfs_insert_fallback_item(
                                page, item, font_measure, base_col_width
                            )
                            if page_vertical and page.rotation == 0:
                                fallback_xrefs = [
                                    xref for xref in page.get_contents() or []
                                    if xref not in fallback_content_before
                                ]
                                fallback_text = str(item[1] if len(item) > 1 else '')
                                if fallback_xrefs and fallback_text:
                                    page_vertical_text_groups.append((fallback_xrefs, fallback_text))
                        except Exception as fallback_error:
                            item_text = str(item[1] if len(item) > 1 else '')[:24]
                            raise RuntimeError(
                                f'第{pn}页文字块写入失败（{item_text}）：{item_error}; 回退写入失败：{fallback_error}'
                            ) from fallback_error
            if page_vertical_chars:
                for column_items in _pdfs_group_vertical_page_chars(page_vertical_chars):
                    written, group_xrefs, group_text = _pdfs_insert_vertical_text_run(
                        page, column_items, font_measure
                    )
                    inserted += written
                    if group_xrefs:
                        page_vertical_text_groups.append((group_xrefs, group_text))

            # Some glyphs can be silently omitted by PDF text extraction even when
            # the insertion call succeeds. Compare this page's OCR text with the
            # current text layer, then retry only missing characters in their own
            # original OCR cells. The final 95% guard remains in place below.
            from collections import Counter
            expected_page_chars = Counter(
                ''.join(_pdfs_clean_chars(block.get('text', '')) for block in mapped_blocks)
            )
            current_page_chars = Counter(_pdfs_clean_chars(page.get_text('text')))
            missing_page_chars = expected_page_chars - current_page_chars
            if missing_page_chars:
                for fallback_item in fallback_candidates:
                    fallback_text = _pdfs_clean_chars(
                        fallback_item[1] if len(fallback_item) > 1 else ''
                    )
                    if not fallback_text or missing_page_chars[fallback_text[0]] <= 0:
                        continue
                    try:
                        fallback_content_before = set(page.get_contents() or [])
                        inserted += _pdfs_insert_fallback_item(
                            page, fallback_item, font_measure, base_col_width
                        )
                        missing_page_chars[fallback_text[0]] -= 1
                        if page_vertical and page.rotation == 0:
                            fallback_xrefs = [
                                xref for xref in page.get_contents() or []
                                if xref not in fallback_content_before
                            ]
                            if fallback_xrefs:
                                page_vertical_text_groups.append((fallback_xrefs, fallback_text[0]))
                    except Exception:
                        # Keep trying other candidate cells; the saved-document
                        # verifier below will report any characters still missing.
                        continue
            if page_vertical_text_groups and page_vertical and page.rotation == 0:
                marked_group_count = _pdfs_mark_vertical_text_groups(
                    page, original_content_xrefs, page_vertical_text_groups
                )
                if not marked_group_count:
                    raise RuntimeError(
                        f'第{pn}页无法建立竖排文字的列级复制结构，已停止导出以免生成单字成行的PDF'
                    )
                tagged_ocr_pages.append((page, marked_group_count))
        if tagged_ocr_pages:
            _pdfs_attach_text_structure_tree(doc, tagged_ocr_pages)
        if inserted <= 0:
            if isinstance(error_detail, dict):
                error_detail['error'] = '未能写入任何坐标文字块'
            try:
                import sys
                print(f"[双层PDF] 跳过 {Path(pdf_path).name}: 未能写入任何坐标文字块", file=sys.stderr, flush=True)
            except Exception:
                pass
            return False
        dual_path = Path(output_path) if output_path else Path(pdf_path).parent / f"{Path(pdf_path).stem}_双层.pdf"
        dual_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_dual_path = dual_path.with_name(
            f".{dual_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            doc.subset_fonts(verbose=False)
        except Exception:
            pass
        doc.save(str(tmp_dual_path), incremental=False, garbage=4, deflate=True, clean=True)

        # 保存后反向提取文字层；字符或坐标不可提取时拒绝保留伪双层PDF。
        from collections import Counter
        verify_doc = fitz.open(str(tmp_dual_path))
        try:
            for pn_key, info in (page_blocks or {}).items():
                try:
                    pn = int(pn_key)
                except Exception:
                    continue
                if pn < 1 or pn > len(verify_doc):
                    raise RuntimeError(f'输出缺少第{pn}页')
                blocks = (info.get('blocks') or []) if isinstance(info, dict) else (info or [])
                expected = ''.join(_pdfs_clean_chars(block.get('text', '')) for block in blocks)
                if not expected:
                    continue
                actual = _pdfs_clean_chars(verify_doc[pn - 1].get_text('text'))
                expected_counter = Counter(expected)
                actual_counter = Counter(actual)
                matched = sum(min(count, actual_counter.get(ch, 0)) for ch, count in expected_counter.items())
                coverage = matched / max(len(expected), 1)
                if coverage < 0.95:
                    missing_counter = expected_counter - actual_counter
                    missing_sample = ''.join(
                        character * min(count, 3)
                        for character, count in missing_counter.most_common(8)
                    )
                    raise RuntimeError(
                        f'第{pn}页文字层字符覆盖率仅{coverage:.1%}，低于95%；缺失字样例：{missing_sample or "（无）"}'
                    )
                words = verify_doc[pn - 1].get_text('words')
                if not words:
                    raise RuntimeError(f'第{pn}页没有可提取的坐标文字')
                verify_page = verify_doc[pn - 1]
                page_rect = verify_page.rect
                for word in words:
                    x0, y0, x1, y1 = word[:4]
                    word_rect = fitz.Rect(x0, y0, x1, y1)
                    if verify_page.rotation:
                        corners = [
                            fitz.Point(word_rect.x0, word_rect.y0) * verify_page.rotation_matrix,
                            fitz.Point(word_rect.x1, word_rect.y0) * verify_page.rotation_matrix,
                            fitz.Point(word_rect.x0, word_rect.y1) * verify_page.rotation_matrix,
                            fitz.Point(word_rect.x1, word_rect.y1) * verify_page.rotation_matrix,
                        ]
                        word_rect = fitz.Rect(
                            min(point.x for point in corners),
                            min(point.y for point in corners),
                            max(point.x for point in corners),
                            max(point.y for point in corners),
                        )
                    if (
                        word_rect.x1 < -1 or word_rect.y1 < -1
                        or word_rect.x0 > page_rect.width + 1
                        or word_rect.y0 > page_rect.height + 1
                    ):
                        raise RuntimeError(f'第{pn}页存在越界文字坐标')
        except Exception:
            verify_doc.close()
            try:
                tmp_dual_path.unlink()
            except OSError:
                pass
            raise
        else:
            verify_doc.close()
        os.replace(str(tmp_dual_path), str(dual_path))
        return True
    except Exception as e:
        if isinstance(error_detail, dict):
            error_detail['error'] = str(e)
        try:
            import sys
            print(f"[双层PDF] 生成失败 {Path(pdf_path).name}: {e}", file=sys.stderr, flush=True)
        except Exception:
            pass
        return False
    finally:
        try:
            if doc is not None:
                doc.close()
        except Exception:
            pass
        try:
            if tmp_dual_path is not None and Path(tmp_dual_path).exists():
                Path(tmp_dual_path).unlink()
        except OSError:
            pass
