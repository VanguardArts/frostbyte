# FrostByte - build & packaging helpers
#   make deb      -> dist/frostbyte_<ver>-1_all.deb   (Debian/Kubuntu/Ubuntu)
#   make tarball  -> dist/frostbyte-<ver>.tar.gz      (source, any distro)
#   make dist     -> both
#   make clean    -> remove dist/
#   make test     -> daemon tests (fake hardware, no root)

VERSION := $(shell grep -Po 'FROSTBYTE_VERSION = "\K[^"]+' common/frostbyte_common.py)

.PHONY: deb rpm pkg tarball dist clean test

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
	python3 -m unittest discover -s tests

clean:
	rm -rf dist
