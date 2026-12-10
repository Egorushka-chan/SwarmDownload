// Shim: absl::numeric/bits aliases over the C++20/23 <bit> facilities.
#ifndef SIM_SHIM_ABSL_NUMERIC_BITS_H_
#define SIM_SHIM_ABSL_NUMERIC_BITS_H_
#include <bit>
#include <cstdint>
namespace absl {
template <typename T>
constexpr int bit_width(T value) {
  return static_cast<int>(std::bit_width(static_cast<uint64_t>(value)));
}
template <typename T>
constexpr int popcount(T value) {
  return static_cast<int>(std::popcount(static_cast<uint64_t>(value)));
}
template <typename T>
constexpr bool has_single_bit(T value) {
  return std::has_single_bit(static_cast<uint64_t>(value));
}
template <typename T>
constexpr T byteswap(T value) {
  return static_cast<T>(std::byteswap(static_cast<uint64_t>(value)));
}
}  // namespace absl
#endif
