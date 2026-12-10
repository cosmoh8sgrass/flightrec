// Codelab Step 2 companion reproducer:
//   - Default: intentional 5-byte heap-buffer-overflow trapped by AddressSanitizer
//   - `--ubsan`: intentional signed integer overflow trapped by UBSan
//
// Build for QNX 8.0 x86_64:
//   q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=address,undefined \
//       -fno-omit-frame-pointer buggy_sensor.cpp -o buggy_sensor_asan -lasan -lubsan   (run: on -ad ./buggy_sensor_asan)

#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstring>

struct TelemetryPacket {
  uint32_t channel;
  char     label[16];
};

int main(int argc, char** argv) {
  if (argc > 1 && std::strcmp(argv[1], "--ubsan") == 0) {
    // Intentional signed integer overflow (trapped by -fsanitize=undefined)
    volatile int32_t tick_us = INT32_MAX - 10;
    int32_t next_tick = tick_us + 50;
    std::printf("Next tick=%d\n", next_tick);
    return 0;
  }

  const char* incoming = (argc > 1) ? argv[1] : "QNX8_OVERFLOW_PAYLOAD";
  const size_t len = std::strlen(incoming);

  auto* pkt = new TelemetryPacket();
  pkt->channel = 1;
  // Intentional heap-buffer-overflow (21 bytes into 16-byte label field,
  // overflowing 5 bytes past the 20-byte TelemetryPacket allocation)
  std::memcpy(pkt->label, incoming, len);
  std::printf("Channel %u label=%.16s\n", pkt->channel, pkt->label);
  delete pkt;
  return 0;
}
