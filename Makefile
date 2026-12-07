CC ?= cc
PYTHON ?= python3
LAKE ?= lake
NVCC ?= nvcc

.PHONY: all cuda check clean
all: build/algosynth-search build/algosynth-structured-search build/algosynth-linear-search

cuda: build/algosynth-search-cuda build/algosynth-structured-cuda build/algosynth-linear-cuda build/math-search-cuda build/cuda-probe

build/math-search-cuda: native/math_search.cu
	mkdir -p build
	$(NVCC) -std=c++17 -O3 -arch=native $< -o $@

build/algosynth-linear-search: native/linear_search.c native/linear_search.h
	mkdir -p build
	$(CC) -std=c11 -O3 -Wall -Wextra -Werror $< -o $@

build/algosynth-linear-cuda: native/linear_search.cu native/linear_search.h
	mkdir -p build
	$(NVCC) -std=c++17 -O3 -arch=native $< -o $@

build/algosynth-search-cuda: native/search_cuda.cu
	mkdir -p build
	$(NVCC) -std=c++17 -O3 -arch=native $< -o $@

build/cuda-probe: native/cuda_probe.cu
	mkdir -p build
	$(NVCC) -std=c++17 -O3 -arch=native $< -o $@

build/algosynth-structured-search: native/structured_search.c native/structured_search.h
	mkdir -p build
	$(CC) -std=c11 -O3 -Wall -Wextra -Werror $< -o $@

build/algosynth-structured-cuda: native/structured_search.cu native/structured_search.h
	mkdir -p build
	$(NVCC) -std=c++17 -O3 -arch=native $< -o $@

build/algosynth-search: native/search.c
	mkdir -p build
	$(CC) -std=c11 -O3 -Wall -Wextra -Werror $< -o $@

check: all
	$(LAKE) build
	$(PYTHON) -m unittest discover -s tests -v

clean:
	rm -rf build .lake/build
