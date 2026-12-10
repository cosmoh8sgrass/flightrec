#pragma once

#include <atomic>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <vector>

#include "flightrec/protocol.h"

namespace flightrec {

// Fixed-capacity pre-allocated record slot (zero heap allocation on the RT hot path).
struct RecordSlot {
  uint16_t channel_id = 0;
  uint32_t sequence = 0;
  uint64_t log_time_ns = 0;
  uint64_t publish_time_ns = 0;
  uint32_t payload_len = 0;
  uint8_t  payload[FLIGHTREC_MAX_PAYLOAD_LEN];
};

// Bounded pre-allocated ring queue decoupling high-priority QNX IPC handlers
// from lower-priority disk / MCAP serialization I/O.
class PreallocatedRingQueue {
 public:
  explicit PreallocatedRingQueue(size_t capacity = 512)
      : capacity_(capacity), slots_(capacity) {}

  // Never allocates memory. Returns false and increments drops if full.
  bool push(uint16_t channel_id,
            uint32_t sequence,
            uint64_t log_time_ns,
            uint64_t publish_time_ns,
            const void* data,
            uint32_t len) {
    if (len > FLIGHTREC_MAX_PAYLOAD_LEN) {
      drops_.fetch_add(1, std::memory_order_relaxed);
      return false;
    }
    std::lock_guard<std::mutex> lock(mu_);
    if (count_ == capacity_) {
      // Overwrite-oldest policy keeps the freshest pre-crash telemetry in the queue
      head_ = (head_ + 1) % capacity_;
      --count_;
      drops_.fetch_add(1, std::memory_order_relaxed);
    }
    RecordSlot& slot = slots_[tail_];
    slot.channel_id = channel_id;
    slot.sequence = sequence;
    slot.log_time_ns = log_time_ns;
    slot.publish_time_ns = publish_time_ns;
    slot.payload_len = len;
    if (len > 0 && data != nullptr) {
      std::memcpy(slot.payload, data, len);
    }
    tail_ = (tail_ + 1) % capacity_;
    ++count_;
    return true;
  }

  bool pop(RecordSlot& out) {
    std::lock_guard<std::mutex> lock(mu_);
    if (count_ == 0) {
      return false;
    }
    const RecordSlot& slot = slots_[head_];
    out.channel_id = slot.channel_id;
    out.sequence = slot.sequence;
    out.log_time_ns = slot.log_time_ns;
    out.publish_time_ns = slot.publish_time_ns;
    out.payload_len = slot.payload_len;
    if (slot.payload_len > 0) {
      std::memcpy(out.payload, slot.payload, slot.payload_len);
    }
    head_ = (head_ + 1) % capacity_;
    --count_;
    return true;
  }

  size_t size() const {
    std::lock_guard<std::mutex> lock(mu_);
    return count_;
  }

  uint64_t drops() const { return drops_.load(std::memory_order_relaxed); }

 private:
  const size_t capacity_;
  std::vector<RecordSlot> slots_;
  size_t head_ = 0;
  size_t tail_ = 0;
  size_t count_ = 0;
  mutable std::mutex mu_;
  std::atomic<uint64_t> drops_{0};
};

// Rolling black-box pre-trigger history buffer (retains the latest N records
// so a crash-triggered snapshot always includes full pre-fault context).
class RollingHistoryBuffer {
 public:
  explicit RollingHistoryBuffer(size_t capacity = 600)
      : capacity_(capacity), slots_(capacity) {}

  void record(const RecordSlot& in) {
    std::lock_guard<std::mutex> lock(mu_);
    RecordSlot& dst = slots_[write_idx_];
    dst.channel_id = in.channel_id;
    dst.sequence = in.sequence;
    dst.log_time_ns = in.log_time_ns;
    dst.publish_time_ns = in.publish_time_ns;
    dst.payload_len = in.payload_len;
    if (in.payload_len > 0) {
      std::memcpy(dst.payload, in.payload, in.payload_len);
    }
    write_idx_ = (write_idx_ + 1) % capacity_;
    if (count_ < capacity_) {
      ++count_;
    }
  }

  // Copies all retained records in strict chronological order for snapshot sealing.
  std::vector<RecordSlot> snapshot() const {
    std::lock_guard<std::mutex> lock(mu_);
    std::vector<RecordSlot> result;
    result.reserve(count_);
    size_t start = (count_ == capacity_) ? write_idx_ : 0;
    for (size_t i = 0; i < count_; ++i) {
      size_t idx = (start + i) % capacity_;
      result.push_back(slots_[idx]);
    }
    return result;
  }

 private:
  const size_t capacity_;
  std::vector<RecordSlot> slots_;
  size_t write_idx_ = 0;
  size_t count_ = 0;
  mutable std::mutex mu_;
};

}  // namespace flightrec
