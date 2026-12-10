# Portable GNU Makefile for building qnx-mcap + /dev/flightrec on:
#   - QNX SDP 8.0 (set QNX=1 and source qnxsdp-env.sh, ARCH=x86_64 or aarch64le)
#   - Linux host (default, for local CI & end-to-end verification)

MCAP_DIR ?= third_party/mcap
BUILD_DIR ?= build
QNX ?= 0
ARCH ?= x86_64

MCAP_INC := $(MCAP_DIR)/cpp/mcap/include
FLIGHTREC_INC := flightrec/include

ifeq ($(QNX),1)
  ifeq ($(ARCH),aarch64le)
    CXX := q++ -Vgcc_ntoaarch64le
  else
    CXX := q++ -Vgcc_ntox86_64
  endif
  CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -D_QNX_SOURCE
  LDFLAGS ?= -lsocket
  TRANSPORT_SRC := flightrec/daemon/resmgr_qnx.cpp
else
  CXX ?= g++
  CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra
  LDFLAGS ?= -pthread
  TRANSPORT_SRC := flightrec/daemon/transport_posix.cpp
endif

MCAP_COMP_FLAGS ?= -DMCAP_COMPRESSION_NO_LZ4 -DMCAP_COMPRESSION_NO_ZSTD
INCLUDES := -I$(MCAP_INC) -I$(FLIGHTREC_INC) -Iflightrec/daemon

BINS := $(BUILD_DIR)/mcap_qnx_tests \
        $(BUILD_DIR)/qnx_mcap_info \
        $(BUILD_DIR)/flightrec_daemon \
        $(BUILD_DIR)/flightrec_ctl \
        $(BUILD_DIR)/veh_ctrl \
        $(BUILD_DIR)/perception_sim \
        $(BUILD_DIR)/ai_planner \
        $(BUILD_DIR)/secpol_verify

.PHONY: all clean test

all: $(BINS)

$(BUILD_DIR):
	@mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/mcap_qnx_tests: ports/mcap/tests/mcap_qnx_tests.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(MCAP_COMP_FLAGS) -I$(MCAP_INC) $< -o $@ $(MCAP_COMP_LIBS)

$(BUILD_DIR)/qnx_mcap_info: ports/mcap/tools/qnx_mcap_info.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(MCAP_COMP_FLAGS) -I$(MCAP_INC) $< -o $@ $(MCAP_COMP_LIBS)

$(BUILD_DIR)/flightrec_daemon: flightrec/daemon/main.cpp flightrec/daemon/mcap_sink.cpp $(TRANSPORT_SRC) | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(MCAP_COMP_FLAGS) $(INCLUDES) $^ -o $@ $(LDFLAGS) $(MCAP_COMP_LIBS)

$(BUILD_DIR)/flightrec_ctl: flightrec/ctl/flightrec_ctl.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $< -o $@ $(LDFLAGS)

$(BUILD_DIR)/veh_ctrl: flightrec/sim/veh_ctrl.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $< -o $@ $(LDFLAGS)

$(BUILD_DIR)/perception_sim: flightrec/sim/perception_sim.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $< -o $@ $(LDFLAGS)

$(BUILD_DIR)/ai_planner: flightrec/sim/ai_planner.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $< -o $@ $(LDFLAGS)

$(BUILD_DIR)/secpol_verify: flightrec/qnx/secpol_verify.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) $(INCLUDES) $< -o $@ $(LDFLAGS)

test: $(BUILD_DIR)/mcap_qnx_tests
	$(BUILD_DIR)/mcap_qnx_tests

clean:
	rm -rf $(BUILD_DIR)
