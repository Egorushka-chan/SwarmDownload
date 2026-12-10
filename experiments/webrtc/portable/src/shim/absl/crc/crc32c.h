// Shim: correct CRC32C (Castagnoli, reflected poly 0x82F63B78), matching
// absl::ComputeCrc32c semantics for the subset used by net/dcsctp/packet.
#ifndef SIM_SHIM_ABSL_CRC_CRC32C_H_
#define SIM_SHIM_ABSL_CRC_CRC32C_H_
#include <cstddef>
#include <cstdint>
#include <span>
#include <string_view>
namespace absl {
class crc32c_t {
 public:
  explicit crc32c_t(uint32_t value) : value_(value) {}
  uint32_t operator*() const { return value_; }
  explicit operator uint32_t() const { return value_; }
  bool operator==(const crc32c_t& other) const { return value_ == other.value_; }

 private:
  uint32_t value_;
};
namespace shim_impl {
inline const uint32_t* Crc32cTable() {
  static uint32_t table[256] = {};
  static bool init = [] {
    for (uint32_t i = 0; i < 256; ++i) {
      uint32_t c = i;
      for (int k = 0; k < 8; ++k) {
        c = (c & 1u) ? (0x82F63B78u ^ (c >> 1)) : (c >> 1);
      }
      table[i] = c;
    }
    return true;
  }();
  (void)init;
  return table;
}
}  // namespace shim_impl
inline crc32c_t ComputeCrc32c(std::span<const uint8_t> data) {
  const uint32_t* table = shim_impl::Crc32cTable();
  uint32_t crc = 0xFFFFFFFFu;
  for (uint8_t byte : data) {
    crc = table[(crc ^ byte) & 0xFFu] ^ (crc >> 8);
  }
  return crc32c_t(crc ^ 0xFFFFFFFFu);
}
inline crc32c_t ComputeCrc32c(std::string_view data) {
  return ComputeCrc32c(std::span<const uint8_t>(
      reinterpret_cast<const uint8_t*>(data.data()), data.size()));
}
}  // namespace absl
#endif
