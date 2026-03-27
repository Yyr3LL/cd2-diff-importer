# cd2-diff-importer

CLI tool for Deep Rock Galactic Custom Difficulty v2 save files (`CD2.sav*`).

It can:
- list parsed difficulty entries
- append one difficulty JSON entry
- append multiple difficulty JSON entries in one run

## Important

- Always backup your original save before editing.
- This tool targets the observed `GVAS` + map format in your CD2 saves.
- If the mod format changes, results may fail and the game may clean/rewrite the file.

## Usage

### List entries

```bash
python3 cd2_tool.py list CD2.sav.backup
```

### Append one entry from JSON file

```bash
python3 cd2_tool.py append CD2.sav.backup CD2.sav.new my_diff.json
```

### Append one entry via paste

```bash
python3 cd2_tool.py append CD2.sav.backup CD2.sav.new -
```

Then paste JSON and press `Ctrl+D`.

### Append many entries

```bash
python3 cd2_tool.py append-many CD2.sav.backup CD2.sav.batch diff1.json diff2.json diff3.json
```

## Building binaries

Local build (requires PyInstaller):

```bash
python3 -m pip install pyinstaller
pyinstaller --onefile cd2_tool.py --name cd2-tool
```

Outputs:
- macOS/Linux: `dist/cd2-tool`
- Windows: `dist/cd2-tool.exe`

This repository includes a GitHub Actions workflow that builds binaries for Linux, macOS, and Windows and attaches them to a release when a version tag is pushed.

## License

MIT
