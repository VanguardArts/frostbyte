# FrostByte - build & packaging helpers
#   make deb      -> dist/frostbyte_<ver>-1_all.deb   (Debian/Kubuntu/Ubuntu)
#   make tarball  -> dist/frostbyte-<ver>.tar.gz      (source, any distro)
#   make dist     -> both
#   make clean    -> remove dist/
#   make test     -> tests (fake hardware, no root)
#   make shots    -> redraw the README screenshots

VERSION := $(shell grep -Po 'FROSTBYTE_VERSION = "\K[^"]+' common/frostbyte_common.py)

PYTHON ?= python3

.PHONY: deb rpm pkg tarball dist clean test shots

deb:
	./packaging/build-deb.sh

rpm:
	./packaging/build-rpm.sh

pkg:
	./packaging/build-pkg.sh

tarball:
	mkdir -p dist
	git archive --format=tar.gz --prefix=frostbyte-$(VERSION)/ \
		-o dist/frostbyte-$(VERSION).tar.gz HEAD
	@echo "dist/frostbyte-$(VERSION).tar.gz"

dist: deb tarball

test:
	$(PYTHON) -m unittest discover -s tests

shots:
	./scripts/screenshots.py

clean:
	rm -rf dist
