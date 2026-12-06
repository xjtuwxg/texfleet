# texfleet: build the single-file zipapp, install it, run the tests.
PY ?= python3
SOURCES := $(shell find texfleet -type f -not -path '*/__pycache__/*' -not -name '*.pyc')

.PHONY: all dist install test vendor clean

all: dist

dist: dist/texfleet

dist/texfleet: $(SOURCES)
	@mkdir -p dist
	$(PY) -c "import sys; sys.path.insert(0, '.'); from texfleet.remote import package_bytes; open('dist/texfleet', 'wb').write(package_bytes())"
	@chmod 755 dist/texfleet
	@echo "built dist/texfleet ($$(du -h dist/texfleet | cut -f1))"

install:
	$(PY) -m texfleet install

test:
	$(PY) -m unittest discover -s tests

vendor:
	./scripts/vendor.sh

clean:
	rm -rf dist
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
