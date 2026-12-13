// Single-producer / single-consumer ring of fixed-size slots.
// The producer (an interrupt) fills a slot in place, then commits it;
// the consumer (the main loop) reads the oldest slot, then releases it.
// No locks: each index is written by only one side.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include <atomic>

namespace ezpp {

template <typename T, size_t N>
class SpscRing {
  static_assert(N >= 2 && (N & (N - 1)) == 0, "N must be a power of two");

 public:
  // Producer side. Returns nullptr when the ring is full.
  T* write_slot() {
    const uint32_t h = head_.load(std::memory_order_relaxed);
    const uint32_t t = tail_.load(std::memory_order_acquire);
    if (h - t >= N) return nullptr;
    return &slots_[h & (N - 1)];
  }
  void commit() { head_.store(head_.load(std::memory_order_relaxed) + 1, std::memory_order_release); }

  // Consumer side. Returns nullptr when the ring is empty.
  const T* read_slot() const {
    const uint32_t t = tail_.load(std::memory_order_relaxed);
    const uint32_t h = head_.load(std::memory_order_acquire);
    if (h == t) return nullptr;
    return &slots_[t & (N - 1)];
  }
  void release() { tail_.store(tail_.load(std::memory_order_relaxed) + 1, std::memory_order_release); }

  size_t size() const {
    return head_.load(std::memory_order_acquire) - tail_.load(std::memory_order_acquire);
  }
  static constexpr size_t capacity() { return N; }
  void clear() {  // only while the producer is stopped
    tail_.store(head_.load(std::memory_order_acquire), std::memory_order_release);
  }

 private:
  T slots_[N];
  std::atomic<uint32_t> head_{0};
  std::atomic<uint32_t> tail_{0};
};

}  // namespace ezpp
