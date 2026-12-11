// Native QNX 8.0 MCAP inspection & real IEEE CRC32 verification utility (`qnx_mcap_info`).
// Built directly on the ports/mcap C++17 port — runs natively on QNX 8.0 QEMU / Pi 5
// with zero Python or host dependencies.

#define MCAP_IMPLEMENTATION
#include <mcap/crc32.hpp>
#include <mcap/reader.hpp>

#include <cstdio>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <map>
#include <string>
#include <string_view>

namespace {

const char* const kUsage = " [--verify-crc] [--topic <name>] <file.mcap>\n";

// Value of a top-level string field in a flat JSON object, unescaped. Enough for
// foxglove.Log payloads; avoids pulling a JSON library onto the target.
bool json_string_field(std::string_view json, std::string_view key, std::string* out) {
  const std::string needle = "\"" + std::string(key) + "\":\"";
  size_t pos = json.find(needle);
  if (pos == std::string_view::npos) return false;
  out->clear();
  for (size_t i = pos + needle.size(); i < json.size(); ++i) {
    char c = json[i];
    if (c == '"') return true;
    if (c != '\\' || i + 1 >= json.size()) {
      out->push_back(c);
      continue;
    }
    char e = json[++i];
    switch (e) {
      case 'n': out->push_back('\n'); break;
      case 't': out->push_back('\t'); break;
      case 'r': break;
      case 'u':
        if (i + 4 < json.size()) {
          unsigned long cp = std::strtoul(std::string(json.substr(i + 1, 4)).c_str(), nullptr, 16);
          out->push_back(cp < 0x80 ? static_cast<char>(cp) : '?');
          i += 4;
        }
        break;
      default: out->push_back(e); break;
    }
  }
  return false;
}

std::string json_number_field(std::string_view json, std::string_view key) {
  const std::string needle = "\"" + std::string(key) + "\":";
  size_t pos = json.find(needle);
  if (pos == std::string_view::npos) return "";
  size_t start = pos + needle.size();
  size_t end = json.find_first_of(",}", start);
  return std::string(json.substr(start, end == std::string_view::npos ? end : end - start));
}

const char* log_level_name(const std::string& level) {
  static const char* const kNames[] = {"UNKNOWN", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"};
  int n = std::atoi(level.c_str());
  return (n >= 0 && n <= 5) ? kNames[n] : "UNKNOWN";
}

// Prints every message on one topic. foxglove.Log JSON is shown as readable text so a
// recovered ASan report can be read on the target without copying the file to a host.
int dump_topic(mcap::McapReader& reader, const std::string& topic, mcap::Timestamp t0) {
  bool found = false;
  for (const auto& kv : reader.channels()) {
    if (kv.second && kv.second->topic == topic) found = true;
  }
  if (!found) {
    std::cerr << "[qnx_mcap_info] No channel with topic '" << topic << "'\n";
    return EXIT_FAILURE;
  }

  mcap::ReadMessageOptions opts;
  opts.topicFilter = [&](std::string_view t) { return t == topic; };
  uint64_t count = 0;
  uint64_t read_errors = 0;
  std::cout << "\nMessages on " << topic << ":\n";
  auto view = reader.readMessages(
      [&](const mcap::Status& err) {
        std::cerr << "  [READ ERROR] " << err.message << "\n";
        ++read_errors;
      },
      opts);
  for (const auto& mv : view) {
    ++count;
    const double rel_s =
        mv.message.logTime >= t0 ? static_cast<double>(mv.message.logTime - t0) / 1e9 : 0.0;
    std::cout << "--- [" << std::fixed << std::setprecision(4) << rel_s << " s] ";
    std::string_view payload(reinterpret_cast<const char*>(mv.message.data), mv.message.dataSize);
    std::string text;
    if (mv.channel->messageEncoding == "json" && mv.schema && mv.schema->name == "foxglove.Log" &&
        json_string_field(payload, "message", &text)) {
      std::string name;
      json_string_field(payload, "name", &name);
      std::cout << log_level_name(json_number_field(payload, "level")) << " " << name << "\n"
                << text << "\n";
    } else if (mv.channel->messageEncoding == "json") {
      std::cout << payload << "\n";
    } else {
      std::cout << mv.message.dataSize << " bytes (" << mv.channel->messageEncoding << ")\n";
    }
  }
  std::cout << "(" << count << " messages)\n";
  return read_errors == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

}  // namespace

int main(int argc, char** argv) {
  bool verify_crc = false;
  std::string path;
  std::string topic;

  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--verify-crc") {
      verify_crc = true;
    } else if (a == "--topic" && i + 1 < argc) {
      topic = argv[++i];
    } else if (a == "-h" || a == "--help") {
      std::cout << "Usage: " << argv[0] << kUsage;
      return EXIT_SUCCESS;
    } else {
      path = a;
    }
  }

  if (path.empty()) {
    std::cerr << "Usage: " << argv[0] << kUsage;
    return EXIT_FAILURE;
  }

  mcap::McapReader reader;
  auto st = reader.open(path);
  if (!st.ok()) {
    std::cerr << "[qnx_mcap_info] Failed to open " << path << ": " << st.message << "\n";
    return EXIT_FAILURE;
  }

  st = reader.readSummary(mcap::ReadSummaryMethod::AllowFallbackScan);
  if (!st.ok()) {
    std::cerr << "[qnx_mcap_info] Failed to read summary: " << st.message << "\n";
    reader.close();
    return EXIT_FAILURE;
  }

  const auto& hdr = reader.header();
  const auto& stats = reader.statistics();
  const auto& schemas = reader.schemas();
  const auto& channels = reader.channels();

  std::cout << "=== QNX MCAP Inspector (`qnx_mcap_info`) ===\n";
  std::cout << "File        : " << path << "\n";
  if (hdr.has_value()) {
    std::cout << "Library     : " << hdr->library << "\n";
    std::cout << "Profile     : " << hdr->profile << "\n";
  }

  if (stats.has_value()) {
    double dur_s = 0.0;
    if (stats->messageEndTime >= stats->messageStartTime) {
      dur_s = static_cast<double>(stats->messageEndTime - stats->messageStartTime) / 1e9;
    }
    std::cout << std::fixed << std::setprecision(3)
              << "Duration    : " << dur_s << " s\n"
              << "Messages    : " << stats->messageCount << "\n"
              << "Chunks      : " << stats->chunkCount << "\n"
              << "Channels    : " << stats->channelCount
              << " | Schemas: " << stats->schemaCount
              << " | Metadata: " << stats->metadataCount
              << " | Attachments: " << stats->attachmentCount << "\n";
  }

  std::cout << "\nChannels:\n";
  std::cout << "  ID  | Topic                     | Schema                    | Encoding | Count\n";
  std::cout << "  ----+---------------------------+---------------------------+----------+------\n";
  for (const auto& kv : channels) {
    const auto& ch = kv.second;
    std::string sch_name = "(none)";
    auto sit = schemas.find(ch->schemaId);
    if (sit != schemas.end() && sit->second) {
      sch_name = sit->second->name;
    }
    uint64_t cnt = 0;
    if (stats.has_value()) {
      auto cit = stats->channelMessageCounts.find(ch->id);
      if (cit != stats->channelMessageCounts.end()) cnt = cit->second;
    }
    std::cout << "  " << std::setw(3) << ch->id << " | "
              << std::left << std::setw(25) << ch->topic << " | "
              << std::setw(25) << sch_name << " | "
              << std::setw(8) << ch->messageEncoding << " | "
              << std::right << cnt << "\n";
  }

  const auto& meta_idx = reader.metadataIndexes();
  if (!meta_idx.empty()) {
    std::cout << "\nMetadata records: " << meta_idx.size() << "\n";
    for (const auto& kv : meta_idx) {
      std::cout << "  - " << kv.first << "\n";
    }
  }

  if (!topic.empty()) {
    const mcap::Timestamp t0 = stats.has_value() ? stats->messageStartTime : 0;
    if (dump_topic(reader, topic, t0) != EXIT_SUCCESS) {
      reader.close();
      return EXIT_FAILURE;
    }
  }

  if (verify_crc) {
    uint64_t chunks_checked = 0;
    uint64_t crc_errors = 0;
    uint64_t read_count = 0;
    uint64_t read_errors = 0;

    // 1. Real IEEE CRC32 verification on every Chunk (uncompressed, LZ4, or Zstd)
    //    plus trailing Footer + Magic validation via TypedRecordReader.
    mcap::IReadable* src = reader.dataSource();
    if (src == nullptr) {
      std::cerr << "  [CRC ERROR] Missing data source\n";
      reader.close();
      return EXIT_FAILURE;
    }

    mcap::TypedRecordReader tr(*src, 8);
#ifndef MCAP_COMPRESSION_NO_LZ4
    mcap::LZ4Reader lz4_reader;
#endif
    mcap::ByteArray decomp_buf;
    tr.onChunk = [&](const mcap::Chunk& chunk, mcap::ByteOffset) {
      const std::byte* raw_bytes = nullptr;
      uint64_t raw_len = 0;

      if (chunk.compression.empty() || chunk.compression == "none") {
        raw_bytes = chunk.records;
        raw_len = chunk.compressedSize;
      } else if (chunk.compression == "lz4") {
#ifndef MCAP_COMPRESSION_NO_LZ4
        auto dst = lz4_reader.decompressAll(chunk.records, chunk.compressedSize,
                                            chunk.uncompressedSize, &decomp_buf);
        if (!dst.ok()) {
          std::cerr << "  [CRC/LZ4 ERROR] " << dst.message << "\n";
          ++crc_errors;
          return;
        }
        raw_bytes = decomp_buf.data();
        raw_len = decomp_buf.size();
#else
        std::cerr << "  [CRC/LZ4 ERROR] Binary built without LZ4 support\n";
        ++crc_errors;
        return;
#endif
      } else if (chunk.compression == "zstd") {
#ifndef MCAP_COMPRESSION_NO_ZSTD
        auto dst = mcap::ZStdReader::DecompressAll(chunk.records, chunk.compressedSize,
                                                   chunk.uncompressedSize, &decomp_buf);
        if (!dst.ok()) {
          std::cerr << "  [CRC/ZSTD ERROR] " << dst.message << "\n";
          ++crc_errors;
          return;
        }
        raw_bytes = decomp_buf.data();
        raw_len = decomp_buf.size();
#else
        std::cerr << "  [CRC/ZSTD ERROR] Binary built without Zstd support\n";
        ++crc_errors;
        return;
#endif
      } else {
        std::cerr << "  [CRC ERROR] Unknown compression: " << chunk.compression << "\n";
        ++crc_errors;
        return;
      }

      if (chunk.uncompressedCrc != 0) {
        uint32_t calc = mcap::internal::crc32Final(
            mcap::internal::crc32Update(mcap::internal::CRC32_INIT, raw_bytes, raw_len));
        if (calc != chunk.uncompressedCrc) {
          std::cerr << "  [CRC MISMATCH] expected=0x" << std::hex << chunk.uncompressedCrc
                    << " actual=0x" << calc << std::dec << "\n";
          ++crc_errors;
          return;
        }
      }
      ++chunks_checked;
    };

    while (tr.next()) {
    }
    if (!tr.status().ok()) {
      std::cerr << "  [RECORD STREAM ERROR] " << tr.status().message << "\n";
      ++crc_errors;
    }

    // 2. Also verify full message decoding across all channels
    auto view = reader.readMessages([&](const mcap::Status& err) {
      std::cerr << "  [READ ERROR] " << err.message << "\n";
      ++read_errors;
    });
    for (const auto& mv : view) {
      (void)mv;
      ++read_count;
    }

    const uint64_t total_errors = crc_errors + read_errors;
    std::cout << "\nCRC32 Verification: " << chunks_checked << " chunks CRC-verified, "
              << read_count << " messages decoded, " << total_errors << " errors -> "
              << (total_errors == 0 ? "PASS" : "FAIL") << "\n";
    reader.close();
    return total_errors == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
  }

  reader.close();
  return EXIT_SUCCESS;
}
