ifndef QCONFIG
QCONFIG=qconfig.mk
endif
include $(QCONFIG)

include $(MKFILES_ROOT)/qmacros.mk

NAME = mcap

# Upstream foxglove/mcap checkout (default: <repo>/third_party/mcap)
QNX_PROJECT_ROOT ?= $(PROJECT_ROOT)/../../third_party/$(NAME)

INSTALL_ROOT ?= $(INSTALL_ROOT_$(OS))
PREFIX ?= usr/local
CMAKE_BUILD_TYPE ?= Release

# Optional compression backends (auto-enabled when installed in $QNX_TARGET or staging)
MCAP_ENABLE_LZ4 ?= AUTO
MCAP_ENABLE_ZSTD ?= AUTO
MCAP_BUILD_TESTS ?= ON

ALL_DEPENDENCIES = $(NAME)_all
.PHONY: $(NAME)_all install clean uninstall

include $(MKFILES_ROOT)/qtargets.mk

CMAKE_FIND_ROOT_PATH := $(QNX_TARGET);$(QNX_TARGET)/$(CPUVARDIR);$(INSTALL_ROOT)/$(CPUVARDIR)
CMAKE_MODULE_PATH := $(QNX_TARGET)/$(CPUVARDIR)/$(PREFIX)/lib/cmake;$(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/lib/cmake

CXXFLAGS += $(FLAGS) \
            -std=c++17 \
            -I$(QNX_TARGET)/$(CPUVARDIR)/$(PREFIX)/include \
            -I$(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/include \
            -D_QNX_SOURCE

LDFLAGS += -Wl,--build-id=md5

CMAKE_ARGS = -DCMAKE_TOOLCHAIN_FILE=$(PROJECT_ROOT)/qnx.nto.toolchain.cmake \
             -DCMAKE_SYSTEM_PROCESSOR=$(CPU) \
             -DCMAKE_CXX_FLAGS="$(CXXFLAGS)" \
             -DCMAKE_EXE_LINKER_FLAGS="$(LDFLAGS)" \
             -DCMAKE_CXX_COMPILER_TARGET=gcc_nto$(CPUVARDIR) \
             -DCMAKE_C_COMPILER_TARGET=gcc_nto$(CPUVARDIR) \
             -DCMAKE_INSTALL_PREFIX=$(INSTALL_ROOT) \
             -DCMAKE_INSTALL_LIBDIR=$(CPUVARDIR)/$(PREFIX)/lib \
             -DCMAKE_INSTALL_BINDIR=$(CPUVARDIR)/$(PREFIX)/bin \
             -DCMAKE_INSTALL_INCLUDEDIR=$(CPUVARDIR)/$(PREFIX)/include \
             -DCMAKE_MODULE_PATH="$(CMAKE_MODULE_PATH)" \
             -DCMAKE_FIND_ROOT_PATH="$(CMAKE_FIND_ROOT_PATH)" \
             -DCMAKE_BUILD_TYPE=$(CMAKE_BUILD_TYPE) \
             -DMCAP_UPSTREAM_DIR=$(QNX_PROJECT_ROOT) \
             -DMCAP_ENABLE_LZ4=$(MCAP_ENABLE_LZ4) \
             -DMCAP_ENABLE_ZSTD=$(MCAP_ENABLE_ZSTD) \
             -DMCAP_BUILD_TESTS=$(MCAP_BUILD_TESTS)

MAKE_ARGS ?= -j $(firstword $(JLEVEL) 1)

ifndef NO_TARGET_OVERRIDE
$(NAME)_all:
	@mkdir -p build
	@cd build && cmake $(CMAKE_ARGS) $(PROJECT_ROOT)
	@cd build && make VERBOSE=1 all $(MAKE_ARGS)

install: $(NAME)_all
	@echo Installing foxglove/mcap QNX 8.0 port...
	@cd build && make VERBOSE=1 install $(MAKE_ARGS)
	@echo Done.

clean iclean spotless:
	rm -rf build

uninstall:
	rm -rf $(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/include/mcap
	rm -rf $(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/lib/cmake/mcap
	rm -rf $(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/lib/pkgconfig/mcap.pc
	rm -rf $(INSTALL_ROOT)/$(CPUVARDIR)/$(PREFIX)/bin/mcap_qnx_tests
endif
