# ModCluster shared core
CC ?= cc
CFLAGS ?= -std=c99 -O2 -Wall -Wextra -pedantic -fPIC
AR ?= ar
BUILD := build
INC := -Iinclude

UNAME_S := $(shell uname -s)
ifeq ($(UNAME_S),Darwin)
  SHLIB := $(BUILD)/libmodcluster_core.dylib
  SHFLAGS := -dynamiclib
else
  SHLIB := $(BUILD)/libmodcluster_core.so
  SHFLAGS := -shared
endif

.PHONY: all shared static test clean wasm

all: shared static

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/modcluster_core.o: src/modcluster_core.c include/modcluster_core.h | $(BUILD)
	$(CC) $(CFLAGS) $(INC) -c $< -o $@

shared: $(SHLIB)
$(SHLIB): $(BUILD)/modcluster_core.o
	$(CC) $(SHFLAGS) -o $@ $^

static: $(BUILD)/libmodcluster_core.a
$(BUILD)/libmodcluster_core.a: $(BUILD)/modcluster_core.o
	$(AR) rcs $@ $^

$(BUILD)/test_core: tests/test_core.c $(BUILD)/libmodcluster_core.a
	$(CC) $(CFLAGS) $(INC) $< $(BUILD)/libmodcluster_core.a -o $@

test: $(BUILD)/test_core
	./$(BUILD)/test_core

wasm:
	./build_wasm.sh

clean:
	rm -rf $(BUILD)
