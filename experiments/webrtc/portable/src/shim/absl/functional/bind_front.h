// Shim: absl::bind_front as std::bind_front (C++20), identical semantics for
// the uses in net/dcsctp.
#ifndef SIM_SHIM_ABSL_FUNCTIONAL_BIND_FRONT_H_
#define SIM_SHIM_ABSL_FUNCTIONAL_BIND_FRONT_H_
#include <functional>
#include <type_traits>
#include <utility>
namespace absl {
template <class F, class... Args>
constexpr auto bind_front(F&& f, Args&&... args) {
  return std::bind_front(std::forward<F>(f), std::forward<Args>(args)...);
}
}  // namespace absl
#endif
