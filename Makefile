# Portable GNU Makefile for building qnx-mcap + /dev/flightrec on:
#   - QNX SDP 8.0 (set QNX=1 and source qnxsdp-env.sh, ARCH=x86_64 or aarch64le)
#   - Linux host (default, for local CI & end-to-end verification)

MCAP_DIR ?= third_party/mcap
BUILD_DIR ?= build
QNX ?= 0
ARCH ?= x86_64

MCAP_INC := $(MCAP_DIR)/cpp/mcap/include
FLIGHTREC_INC := flightrec/include

# Flags the code needs are kept apart from CXXFLAGS/LDFLAGS, so a CXXFLAGS from the
# environment or the command line (e.g. CXXFLAGS=-g) adds to them instead of dropping -std=c++17.
ifeq ($(QNX),1)
  ifeq ($(ARCH),aarch64le)
    CXX := q++ -Vgcc_ntoaarch64le
  else
    CXX := q++ -Vgcc_ntox86_64
  endif
  BASE_CXXFLAGS := -std=c++17 -D_QNX_SOURCE
  BASE_LDLIBS := -lsocket
  TRANSPORT_SRC := flightrec/daemon/resmgr_qnx.cpp
else
  BASE_CXXFLAGS := -std=c++17
  BASE_LDLIBS := -pthread
  TRANSPORT_SRC := flightrec/daemon/transport_posix.cpp
endif
CXXFLAGS ?= -O2 -Wall -Wextra
LDFLAGS ?=
ALL_CXXFLAGS := $(BASE_CXXFLAGS) $(CXXFLAGS)
ALL_LDLIBS := $(LDFLAGS) $(BASE_LDLIBS)

MCAP_COMP_FLAGS ?= -DMCAP_COMPRESSION_NO_LZ4 -DMCAP_COMPRESSION_NO_ZSTD
MCAP_COMP_LIBS ?=
INCLUDES := -I$(MCAP_INC) -I$(FLIGHTREC_INC) -Iflightrec/daemon

# Every binary includes these headers, so an edit to one rebuilds them all.
HEADERS := $(wildcard $(FLIGHTREC_INC)/*.hpp $(FLIGHTREC_INC)/*/*.hpp flightrec/daemon/*.hpp \
                      $(MCAP_INC)/mcap/*.hpp $(MCAP_INC)/mcap/*.inl)

# Rebuild when the compiler or flags change, e.g. MCAP_COMP_FLAGS switching LZ4/Zstd on;
# otherwise a binary built without codecs is reused and records uncompressed files.
FLAGS_STAMP := $(BUILD_DIR)/.build-flags
BUILD_SIGNATURE := $(CXX) $(ALL_CXXFLAGS) $(MCAP_COMP_FLAGS) $(MCAP_COMP_LIBS) $(ALL_LDLIBS)
DEPS := $(HEADERS) $(FLAGS_STAMP)

BINS := $(BUILD_DIR)/mcap_qnx_tests \
        $(BUILD_DIR)/qnx_mcap_info \
        $(BUILD_DIR)/flightrec_daemon \
        $(BUILD_DIR)/flightrec_ctl \
        $(BUILD_DIR)/veh_ctrl \
        $(BUILD_DIR)/perception_sim \
        $(BUILD_DIR)/ai_planner \
        $(BUILD_DIR)/cpu_load \
        $(BUILD_DIR)/secpol_verify

.PHONY: all clean test FORCE

all: $(BINS)

$(BUILD_DIR):
	@mkdir -p $(BUILD_DIR)

$(FLAGS_STAMP): FORCE | $(BUILD_DIR)
	@echo '$(BUILD_SIGNATURE)' | cmp -s - $@ || echo '$(BUILD_SIGNATURE)' > $@

$(BUILD_DIR)/mcap_qnx_tests: ports/mcap/tests/mcap_qnx_tests.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(MCAP_COMP_FLAGS) -I$(MCAP_INC) $< -o $@ $(MCAP_COMP_LIBS)

$(BUILD_DIR)/qnx_mcap_info: ports/mcap/tools/qnx_mcap_info.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(MCAP_COMP_FLAGS) -I$(MCAP_INC) $< -o $@ $(MCAP_COMP_LIBS)

$(BUILD_DIR)/flightrec_daemon: flightrec/daemon/main.cpp flightrec/daemon/mcap_sink.cpp $(TRANSPORT_SRC) $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(MCAP_COMP_FLAGS) $(INCLUDES) $(filter %.cpp,$^) -o $@ $(ALL_LDLIBS) $(MCAP_COMP_LIBS)

$(BUILD_DIR)/flightrec_ctl: flightrec/ctl/flightrec_ctl.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(INCLUDES) $< -o $@ $(ALL_LDLIBS)

$(BUILD_DIR)/veh_ctrl: flightrec/sim/veh_ctrl.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(INCLUDES) $< -o $@ $(ALL_LDLIBS)

$(BUILD_DIR)/perception_sim: flightrec/sim/perception_sim.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(INCLUDES) $< -o $@ $(ALL_LDLIBS)

$(BUILD_DIR)/ai_planner: flightrec/sim/ai_planner.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(INCLUDES) $< -o $@ $(ALL_LDLIBS)

$(BUILD_DIR)/cpu_load: flightrec/sim/cpu_load.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) -I$(FLIGHTREC_INC) $< -o $@ $(ALL_LDLIBS)

$(BUILD_DIR)/secpol_verify: flightrec/qnx/secpol_verify.cpp $(DEPS) | $(BUILD_DIR)
	$(CXX) $(ALL_CXXFLAGS) $(INCLUDES) $< -o $@ $(ALL_LDLIBS)

test: $(BUILD_DIR)/mcap_qnx_tests
	$(BUILD_DIR)/mcap_qnx_tests

clean:
	rm -rf $(BUILD_DIR)
