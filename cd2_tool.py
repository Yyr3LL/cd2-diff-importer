import argparse
import datetime
import json
import shutil
import struct
import sys
from pathlib import Path


NEEDLE = b'{"Name":"'


def _find_json_end(data, start):
    depth = 0
    in_string = False
    escaped = False
    idx = start

    while idx < len(data):
        current = data[idx]

        if in_string:
            if escaped:
                escaped = False
            elif current == 0x5C:
                escaped = True
            elif current == 0x22:
                in_string = False
        else:
            if current == 0x22:
                in_string = True
            elif current == 0x7B:
                depth += 1
            elif current == 0x7D:
                depth -= 1
                if depth == 0:
                    return idx + 1

        idx += 1

    return None


def find_blocks(data):
    blocks = []
    idx = 0

    while idx < len(data) - 8:
        if data[idx + 4 : idx + 4 + len(NEEDLE)] == NEEDLE:
            length = struct.unpack_from('<I', data, idx)[0]
            json_start = idx + 4
            json_end = _find_json_end(data, json_start)

            if not json_end:
                idx += 1
                continue

            json_raw = data[json_start:json_end]
            json_len = json_end - json_start

            if length not in (json_len, json_len + 1):
                idx += 1
                continue

            has_null = json_end < len(data) and data[json_end] == 0
            key_len_offset = None
            key = None

            for candidate in range(max(0, idx - 128), idx):
                candidate_len = struct.unpack_from('<I', data, candidate)[0]
                if 1 <= candidate_len <= 256 and candidate + 4 + candidate_len == idx:
                    candidate_key = data[candidate + 4 : idx]
                    if candidate_key.endswith(b'\x00'):
                        candidate_key = candidate_key[:-1]

                    if candidate_key and all(32 <= c <= 126 for c in candidate_key):
                        key_len_offset = candidate
                        key = candidate_key.decode('utf-8', errors='ignore')
                        break

            try:
                parsed = json.loads(json_raw.decode('utf-8'))
            except Exception:
                idx += 1
                continue

            name = parsed.get('Name')

            blocks.append(
                {
                    'len_offset': idx,
                    'json_start': json_start,
                    'json_end': json_end,
                    'json_len': json_len,
                    'has_null': has_null,
                    'key_len_offset': key_len_offset,
                    'key': key,
                    'name': name,
                    'parsed': parsed,
                }
            )

            idx = json_end + (1 if has_null else 0)
            continue

        idx += 1

    return blocks


def list_difficulties(path):
    data = Path(path).read_bytes()
    blocks = find_blocks(data)

    for number, block in enumerate(blocks, start=1):
        key_name = block['key'] if block['key'] else '<no-key>'
        difficulty_name = block['name'] if block['name'] else '<no-name>'
        print(f"{number:03d}. key={key_name} | name={difficulty_name}")

    print(f"\nTotal parsed difficulties: {len(blocks)}")


def _build_entry_blob(entry):
    text = json.dumps(entry, ensure_ascii=False, separators=(',', ':'))
    encoded = text.encode('utf-8')
    length_field = struct.pack('<I', len(encoded) + 1)
    return length_field + encoded + b'\x00'


def _find_difficulties_map_offsets(data, blocks):
    marker = b'Difficulties\x00\x0c\x00\x00\x00MapProperty\x00'
    marker_offset = data.find(marker)
    if marker_offset == -1:
        raise RuntimeError('Could not find Difficulties MapProperty header.')

    size_offset = marker_offset + len(b'Difficulties\x00') + 4 + len(b'MapProperty\x00')

    if not blocks:
        raise RuntimeError('No parsed blocks found for Difficulties map count detection.')

    first_block = blocks[0]
    key_len_offset = first_block.get('key_len_offset')
    if key_len_offset is None:
        raise RuntimeError('Could not detect first key length offset for Difficulties map count.')

    count_offset = key_len_offset - 4
    if count_offset < 0:
        raise RuntimeError('Computed invalid map count offset.')

    return size_offset, count_offset


def _load_entry_from_source(json_source):
    if json_source == '-':
        raw = sys.stdin.read()
    else:
        raw = Path(json_source).read_text(encoding='utf-8')

    entry = json.loads(raw)
    if not isinstance(entry, dict):
        raise RuntimeError('Input JSON must be an object.')
    if 'Name' not in entry:
        raise RuntimeError('Input JSON must contain a "Name" field.')

    return entry


def _load_entry_from_text(raw):
    entry = json.loads(raw)
    if not isinstance(entry, dict):
        raise RuntimeError('Input JSON must be an object.')
    if 'Name' not in entry:
        raise RuntimeError('Input JSON must contain a "Name" field.')
    return entry


def _append_entry_to_data(source_data, new_entry):
    blocks = find_blocks(source_data)

    if not blocks:
        raise RuntimeError('No difficulty blocks found in source save file.')

    anchor = blocks[-1]
    anchor_end = anchor['json_end'] + (1 if anchor['has_null'] else 0)

    key_name = new_entry['Name']
    key_encoded = key_name.encode('utf-8') + b'\x00'
    key_len = struct.pack('<I', len(key_encoded))

    new_blob = key_len + key_encoded + _build_entry_blob(new_entry)

    map_size_offset, map_count_offset = _find_difficulties_map_offsets(source_data, blocks)
    old_map_size = struct.unpack_from('<Q', source_data, map_size_offset)[0]
    old_map_count = struct.unpack_from('<I', source_data, map_count_offset)[0]

    new_map_size = old_map_size + len(new_blob)
    new_map_count = old_map_count + 1

    patched = source_data[:anchor_end] + new_blob + source_data[anchor_end:]
    patched = bytearray(patched)
    struct.pack_into('<Q', patched, map_size_offset, new_map_size)
    struct.pack_into('<I', patched, map_count_offset, new_map_count)

    return bytes(patched), old_map_size, new_map_size, old_map_count, new_map_count, key_name


def _remove_entries_from_data(source_data, delete_indices):
    blocks = find_blocks(source_data)
    if not blocks:
        raise RuntimeError('No difficulty blocks found in source save file.')

    delete_indices = sorted(set(delete_indices))
    for idx in delete_indices:
        if idx < 0 or idx >= len(blocks):
            raise RuntimeError(f'Invalid difficulty index: {idx}')

    map_size_offset, map_count_offset = _find_difficulties_map_offsets(source_data, blocks)
    old_map_size = struct.unpack_from('<Q', source_data, map_size_offset)[0]
    old_map_count = struct.unpack_from('<I', source_data, map_count_offset)[0]

    ranges = []
    removed_names = []
    for idx in delete_indices:
        block = blocks[idx]
        start = block.get('key_len_offset')
        if start is None:
            raise RuntimeError('Could not detect block key length offset for deletion.')
        end = block['json_end'] + (1 if block['has_null'] else 0)
        ranges.append((start, end))
        removed_names.append(block.get('name') or block.get('key') or f'<index-{idx}>')

    ranges.sort()
    rebuilt = bytearray()
    cursor = 0
    removed_bytes = 0
    for start, end in ranges:
        rebuilt.extend(source_data[cursor:start])
        removed_bytes += end - start
        cursor = end
    rebuilt.extend(source_data[cursor:])

    new_map_size = old_map_size - removed_bytes
    new_map_count = old_map_count - len(delete_indices)
    struct.pack_into('<Q', rebuilt, map_size_offset, new_map_size)
    struct.pack_into('<I', rebuilt, map_count_offset, new_map_count)

    return bytes(rebuilt), old_map_size, new_map_size, old_map_count, new_map_count, removed_names


def _create_backup_if_exists(path):
    path_obj = Path(path)
    if not path_obj.exists():
        return None

    timestamp = datetime.datetime.now(datetime.UTC).strftime('%Y%m%d-%H%M%S')
    backup_path = path_obj.with_name(f'{path_obj.name}.bak.{timestamp}')
    shutil.copy2(path_obj, backup_path)
    return backup_path


def _write_save_with_backup(dst_path, data):
    backup_path = _create_backup_if_exists(dst_path)
    Path(dst_path).write_bytes(data)
    return backup_path


def _get_block_display_name(block):
    return block.get('name') or block.get('key') or '<no-name>'


def _get_block_display_key(block):
    return block.get('key') or '<no-key>'


def append_difficulty(src_path, dst_path, json_source):
    source_data = Path(src_path).read_bytes()
    new_entry = _load_entry_from_source(json_source)
    patched, old_map_size, new_map_size, old_map_count, new_map_count, key_name = _append_entry_to_data(
        source_data, new_entry
    )

    backup_path = _write_save_with_backup(dst_path, patched)

    print(f"Created: {dst_path}")
    if backup_path:
        print(f'Backup created: {backup_path}')
    print(f'Appended entry: {key_name}')
    print(f'Map bytes: {old_map_size} -> {new_map_size}')
    print(f'Map count: {old_map_count} -> {new_map_count}')
    print('NOTE: This append approach is experimental and may fail if the mod stores additional counters/indexes elsewhere.')


def append_many_difficulties(src_path, dst_path, json_sources):
    data = Path(src_path).read_bytes()
    names = []

    for json_source in json_sources:
        entry = _load_entry_from_source(json_source)
        data, _, _, _, _, key_name = _append_entry_to_data(data, entry)
        names.append(key_name)

    backup_path = _write_save_with_backup(dst_path, data)

    print(f"Created: {dst_path}")
    if backup_path:
        print(f'Backup created: {backup_path}')
    print('Appended entries:')
    for number, name in enumerate(names, start=1):
        print(f'  {number}. {name}')
    print('NOTE: This append approach is experimental and may fail if the mod stores additional counters/indexes elsewhere.')


def run_ui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    settings_path = Path.home() / '.cd2_tool_ui_settings.json'

    def load_settings():
        if not settings_path.exists():
            return {'src_sav': '', 'dst_sav': ''}
        try:
            parsed = json.loads(settings_path.read_text(encoding='utf-8'))
        except Exception:
            return {'src_sav': '', 'dst_sav': ''}
        return {
            'src_sav': parsed.get('src_sav', ''),
            'dst_sav': parsed.get('dst_sav', ''),
        }

    def save_settings():
        settings_path.write_text(
            json.dumps({'src_sav': src_var.get().strip(), 'dst_sav': dst_var.get().strip()}, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    def get_active_save_path():
        src = src_var.get().strip()
        dst = dst_var.get().strip()
        if not src or not dst:
            raise RuntimeError('Both source and destination save paths are required.')

        dst_path = Path(dst)
        if dst_path.exists():
            return dst_path

        src_path = Path(src)
        if src_path.exists():
            return src_path

        raise RuntimeError('Neither destination nor source save exists.')

    def get_active_data():
        return get_active_save_path().read_bytes()

    def rewrite_destination(data):
        dst = dst_var.get().strip()
        if not dst:
            raise RuntimeError('Destination save path is required.')
        backup_path = _write_save_with_backup(dst, data)
        save_settings()
        return backup_path

    current_blocks = []

    def render_current_block():
        idx = diffs_combo.current()
        details_text.configure(state='normal')
        details_text.delete('1.0', 'end')
        if idx < 0 or idx >= len(current_blocks):
            details_text.insert('1.0', '')
            details_text.configure(state='disabled')
            return
        details_text.insert('1.0', json.dumps(current_blocks[idx]['parsed'], ensure_ascii=False, indent=2))
        details_text.configure(state='disabled')

    def refresh_diffs():
        nonlocal current_blocks
        try:
            data = get_active_data()
            current_blocks = find_blocks(data)
        except Exception as exc:
            current_blocks = []
            diffs_combo['values'] = []
            diffs_combo.set('')
            details_text.configure(state='normal')
            details_text.delete('1.0', 'end')
            details_text.insert('1.0', f'Cannot load save: {exc}')
            details_text.configure(state='disabled')
            return

        labels = []
        for number, block in enumerate(current_blocks, start=1):
            key_name = _get_block_display_key(block)
            diff_name = _get_block_display_name(block)
            labels.append(f'{number:03d}. {diff_name} [{key_name}]')

        diffs_combo['values'] = labels
        if labels:
            diffs_combo.current(0)
        else:
            diffs_combo.set('')
        render_current_block()

    def choose_source():
        selected = filedialog.askopenfilename(title='Select source CD2.sav', filetypes=[('Save files', '*.sav*'), ('All files', '*.*')])
        if selected:
            src_var.set(selected)
            save_settings()
            refresh_diffs()

    def choose_destination():
        selected = filedialog.asksaveasfilename(
            title='Select destination CD2.sav',
            defaultextension='.sav',
            filetypes=[('Save files', '*.sav*'), ('All files', '*.*')],
        )
        if selected:
            dst_var.set(selected)
            save_settings()
            refresh_diffs()

    def append_entry_from_raw(raw, source_label):
        try:
            data = get_active_data()
            entry = _load_entry_from_text(raw)
            patched, _, _, _, _, key_name = _append_entry_to_data(data, entry)
            backup = rewrite_destination(patched)
            refresh_diffs()
        except Exception as exc:
            messagebox.showerror('Append failed', str(exc))
            return

        backup_note = f'\nBackup: {backup}' if backup else ''
        messagebox.showinfo('Append complete', f'Appended: {key_name}\nFrom: {source_label}{backup_note}')

    def append_from_clipboard_event(_event=None):
        focused = root.focus_get()
        if focused is not None and focused.winfo_class() in {'Entry', 'TEntry', 'Text'}:
            return
        try:
            raw = root.clipboard_get()
        except Exception as exc:
            messagebox.showerror('Paste failed', f'Could not read clipboard: {exc}')
            return 'break'
        append_entry_from_raw(raw, 'clipboard')
        return 'break'

    def append_from_files():
        selected = filedialog.askopenfilenames(title='Select JSON diff files', filetypes=[('JSON files', '*.json'), ('All files', '*.*')])
        if not selected:
            return

        try:
            data = get_active_data()
            appended = []
            for item in selected:
                entry = _load_entry_from_source(item)
                data, _, _, _, _, key_name = _append_entry_to_data(data, entry)
                appended.append(key_name)
            backup = rewrite_destination(data)
            refresh_diffs()
        except Exception as exc:
            messagebox.showerror('Append files failed', str(exc))
            return

        appended_lines = '\n'.join(f'- {name}' for name in appended)
        backup_note = f'\nBackup: {backup}' if backup else ''
        messagebox.showinfo('Append complete', f'Appended entries:\n{appended_lines}{backup_note}')

    def delete_selected():
        idx = diffs_combo.current()
        if idx < 0 or idx >= len(current_blocks):
            messagebox.showwarning('Delete', 'No diff selected.')
            return

        selected_name = _get_block_display_name(current_blocks[idx])
        if not messagebox.askyesno('Confirm deletion', f'Delete selected diff: {selected_name}?'):
            return

        try:
            data = get_active_data()
            patched, _, _, _, _, removed = _remove_entries_from_data(data, [idx])
            backup = rewrite_destination(patched)
            refresh_diffs()
        except Exception as exc:
            messagebox.showerror('Delete failed', str(exc))
            return

        removed_lines = '\n'.join(f'- {name}' for name in removed)
        backup_note = f'\nBackup: {backup}' if backup else ''
        messagebox.showinfo('Delete complete', f'Removed entries:\n{removed_lines}{backup_note}')

    settings = load_settings()

    root = tk.Tk()
    root.title('CD2 Diff Importer')
    root.geometry('900x620')

    frame = ttk.Frame(root, padding=10)
    frame.pack(fill='both', expand=True)

    src_var = tk.StringVar(value=settings['src_sav'])
    dst_var = tk.StringVar(value=settings['dst_sav'])

    ttk.Label(frame, text='Source save file (main CD2.sav):').grid(row=0, column=0, sticky='w')
    src_entry = ttk.Entry(frame, textvariable=src_var)
    src_entry.grid(row=1, column=0, sticky='ew', padx=(0, 8))
    ttk.Button(frame, text='Browse...', command=choose_source).grid(row=1, column=1, sticky='ew')

    ttk.Label(frame, text='Destination save file (rewritten on append/delete):').grid(row=2, column=0, sticky='w', pady=(10, 0))
    dst_entry = ttk.Entry(frame, textvariable=dst_var)
    dst_entry.grid(row=3, column=0, sticky='ew', padx=(0, 8))
    ttk.Button(frame, text='Browse...', command=choose_destination).grid(row=3, column=1, sticky='ew')

    ttk.Button(frame, text='Save settings + Reload', command=lambda: (save_settings(), refresh_diffs())).grid(row=4, column=0, columnspan=2, sticky='ew', pady=(10, 0))

    ttk.Separator(frame).grid(row=5, column=0, columnspan=2, sticky='ew', pady=10)

    ttk.Label(frame, text='All parsed diffs (dropdown):').grid(row=6, column=0, sticky='w')
    diffs_combo = ttk.Combobox(frame, state='readonly')
    diffs_combo.grid(row=7, column=0, columnspan=2, sticky='ew')
    diffs_combo.bind('<<ComboboxSelected>>', lambda _event: render_current_block())

    details_text = tk.Text(frame, wrap='none', height=20)
    details_text.grid(row=8, column=0, columnspan=2, sticky='nsew', pady=(8, 0))
    details_text.configure(state='disabled')

    actions = ttk.Frame(frame)
    actions.grid(row=9, column=0, columnspan=2, sticky='ew', pady=(10, 0))
    actions.columnconfigure(0, weight=1)
    actions.columnconfigure(1, weight=1)
    actions.columnconfigure(2, weight=1)

    is_macos = sys.platform == 'darwin'
    shortcut_hint = 'Cmd+V' if is_macos else 'Ctrl+V'
    ttk.Button(actions, text='Append JSON file(s)...', command=append_from_files).grid(row=0, column=0, sticky='ew', padx=(0, 6))
    ttk.Button(actions, text=f'Paste JSON from clipboard ({shortcut_hint})', command=append_from_clipboard_event).grid(row=0, column=1, sticky='ew', padx=6)
    ttk.Button(actions, text='Delete selected diff', command=delete_selected).grid(row=0, column=2, sticky='ew', padx=(6, 0))

    hint = ttk.Label(frame, text=f'Tip: Press {shortcut_hint} anywhere in this window to append JSON diff from clipboard automatically.')
    hint.grid(row=10, column=0, columnspan=2, sticky='w', pady=(8, 0))

    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(8, weight=1)

    src_entry.bind('<FocusOut>', lambda _event: save_settings())
    dst_entry.bind('<FocusOut>', lambda _event: save_settings())
    root.bind_all('<Control-v>', append_from_clipboard_event)
    if is_macos:
        root.bind_all('<Command-v>', append_from_clipboard_event)

    refresh_diffs()
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='CD2 save helper for listing and append attempts.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    list_parser = subparsers.add_parser('list', help='List parsed difficulty entries in a save file.')
    list_parser.add_argument('sav_path', help='Path to CD2.sav.backup (or similar).')

    append_parser = subparsers.add_parser('append', help='Append one difficulty JSON entry to a new save file.')
    append_parser.add_argument('src_sav', help='Source save path (working input).')
    append_parser.add_argument('dst_sav', help='Destination save path (new output).')
    append_parser.add_argument(
        'json_source',
        help='Path to JSON file, or - to read JSON from stdin (paste then Ctrl+D).',
    )

    append_many_parser = subparsers.add_parser('append-many', help='Append multiple difficulty JSON entries to a new save file.')
    append_many_parser.add_argument('src_sav', help='Source save path (working input).')
    append_many_parser.add_argument('dst_sav', help='Destination save path (new output).')
    append_many_parser.add_argument('json_sources', nargs='+', help='One or more JSON file paths, or - to read one entry from stdin.')
    subparsers.add_parser('ui', help='Launch Tkinter UI for listing, appending and deleting diffs.')

    args = parser.parse_args()

    if args.command == 'list':
        list_difficulties(args.sav_path)
        return

    if args.command == 'append':
        append_difficulty(args.src_sav, args.dst_sav, args.json_source)
        return

    if args.command == 'append-many':
        append_many_difficulties(args.src_sav, args.dst_sav, args.json_sources)
        return

    if args.command == 'ui':
        run_ui()
        return


if __name__ == '__main__':
    main()
