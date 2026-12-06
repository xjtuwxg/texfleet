# texd: build the single-file zipapp, install it, run the tests.
PY ?= python3
SOURCES := $(shell find texd -type f -not -path '*/__pycache__/*' -not -name '*.pyc')

.PHONY: all dist install test vendor clean

all: dist

dist: dist/texd

dist/texd: $(SOURCES)
	@mkdir -p dist
	$(PY) -c "import sys; sys.path.insert(0, '.'); from texd.remote import package_bytes; open('dist/texd', 'wb').write(package_bytes())"
	@chmod 755 dist/texd
	@echo "built dist/texd ($$(du -h dist/texd | cut -f1))"

install:
	$(PY) -m texd install

test:
	$(PY) -m unittest discover -s tests

vendor:
	./scripts/vendor.sh

clean:
	rm -rf dist
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
