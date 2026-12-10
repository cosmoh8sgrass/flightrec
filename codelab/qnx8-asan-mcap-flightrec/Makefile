QNX ?= 0
ARCH ?= x86_64

ifeq ($(QNX),1)
  ifeq ($(ARCH),aarch64le)
    CXX := q++ -Vgcc_ntoaarch64le
  else
    CXX := q++ -Vgcc_ntox86_64
  endif
else
  CXX ?= g++
endif

CXXFLAGS := -std=c++17 -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer

all: buggy_sensor_asan

buggy_sensor_asan: buggy_sensor.cpp
	$(CXX) $(CXXFLAGS) $< -o $@

clean:
	rm -f buggy_sensor_asan
