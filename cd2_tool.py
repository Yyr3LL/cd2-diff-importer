import argparse
import json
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


def append_difficulty(src_path, dst_path, json_source):
    source_data = Path(src_path).read_bytes()
    new_entry = _load_entry_from_source(json_source)
    patched, old_map_size, new_map_size, old_map_count, new_map_count, key_name = _append_entry_to_data(
        source_data, new_entry
    )

    Path(dst_path).write_bytes(patched)

    print(f"Created: {dst_path}")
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

    Path(dst_path).write_bytes(data)

    print(f"Created: {dst_path}")
    print('Appended entries:')
    for number, name in enumerate(names, start=1):
        print(f'  {number}. {name}')
    print('NOTE: This append approach is experimental and may fail if the mod stores additional counters/indexes elsewhere.')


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


if __name__ == '__main__':
    main()
