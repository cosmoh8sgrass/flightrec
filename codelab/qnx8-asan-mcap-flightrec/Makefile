QNX ?= 0
ARCH ?= x86_64

ifeq ($(QNX),1)
  ifeq ($(ARCH),aarch64le)
    CXX := q++ -Vgcc_ntoaarch64le
  else
    CXX := q++ -Vgcc_ntox86_64
  endif
  # q++ does not add the sanitizer runtimes for -fsanitize; link them explicitly.
  # They come with com.qnx.qnx800.target.tools.cpp (libasan.so.8, libubsan.so.1).
  # On the target, run the binary with `on -ad` (the ASan runtime refuses ASLR).
  ASAN_LIBS := -lasan -lubsan
else
  CXX ?= g++
  ASAN_LIBS :=
endif

# ASan + UBSan: needs the sanitizer runtime (libasan.so.8 / libubsan.so.1).
ASAN_FLAGS := -std=c++17 -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer
# UBSan in trap mode: no runtime library needed; a violation raises SIGILL.
UBSAN_TRAP_FLAGS := -std=c++17 -g -O1 -fsanitize=undefined -fsanitize-undefined-trap-on-error
# Plain build, to run under QNX's librcheck (LD_PRELOAD=librcheck.so).
PLAIN_FLAGS := -std=c++17 -g -O0

all: buggy_sensor_asan buggy_sensor_ubsan buggy_sensor

asan: buggy_sensor_asan

buggy_sensor_asan: buggy_sensor.cpp
	$(CXX) $(ASAN_FLAGS) $< -o $@ $(ASAN_LIBS)

buggy_sensor_ubsan: buggy_sensor.cpp
	$(CXX) $(UBSAN_TRAP_FLAGS) $< -o $@

buggy_sensor: buggy_sensor.cpp
	$(CXX) $(PLAIN_FLAGS) $< -o $@

clean:
	rm -f buggy_sensor_asan buggy_sensor_ubsan buggy_sensor

.PHONY: all asan clean
