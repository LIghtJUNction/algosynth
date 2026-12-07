CC ?= cc
PYTHON ?= python3
LAKE ?= lake

.PHONY: all check clean
all: build/algosynth-search

build/algosynth-search: native/search.c
	mkdir -p build
	$(CC) -std=c11 -O3 -Wall -Wextra -Werror $< -o $@

check: all
	$(LAKE) build
	$(PYTHON) -m unittest discover -s tests -v

clean:
	rm -rf build .lake/build
