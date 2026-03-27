PYTHON ?= python3

.PHONY: check build clean

check:
	$(PYTHON) -m py_compile cd2_tool.py

build:
	$(PYTHON) -m pip install --upgrade pip pyinstaller
	pyinstaller --onefile cd2_tool.py --name cd2-tool

clean:
	rm -rf build dist __pycache__ *.spec
