// Shim: absl::WrapUnique takes ownership of a raw pointer (same as upstream).
#ifndef SIM_SHIM_ABSL_MEMORY_MEMORY_H_
#define SIM_SHIM_ABSL_MEMORY_MEMORY_H_
#include <memory>
namespace absl {
template <typename T>
std::unique_ptr<T> WrapUnique(T* ptr) {
  return std::unique_ptr<T>(ptr);
}
}  // namespace absl
#endif
