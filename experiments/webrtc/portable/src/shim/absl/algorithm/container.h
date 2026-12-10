// Shim: absl::c_* algorithms over std algorithms (subset used by net/dcsctp
// and rtc_base containers in this build).
#ifndef SIM_SHIM_ABSL_ALGORITHM_CONTAINER_H_
#define SIM_SHIM_ABSL_ALGORITHM_CONTAINER_H_
#include <algorithm>
#include <iterator>
#include <numeric>
#include <type_traits>
#include <utility>
namespace absl {
namespace shim_impl {
template <typename C>
constexpr auto begin(C&& c) -> decltype(std::begin(std::forward<C>(c))) {
  return std::begin(std::forward<C>(c));
}
template <typename C>
constexpr auto end(C&& c) -> decltype(std::end(std::forward<C>(c))) {
  return std::end(std::forward<C>(c));
}
}  // namespace shim_impl
template <typename C, typename T>
constexpr auto c_accumulate(C&& c, T init) {
  return std::accumulate(shim_impl::begin(c), shim_impl::end(c), init);
}
template <typename C, typename T, typename Op>
constexpr auto c_accumulate(C&& c, T init, Op&& op) {
  return std::accumulate(shim_impl::begin(c), shim_impl::end(c), init,
                         std::forward<Op>(op));
}
template <typename C, typename Pred>
constexpr auto c_count_if(C&& c, Pred&& pred) {
  return std::count_if(shim_impl::begin(c), shim_impl::end(c),
                       std::forward<Pred>(pred));
}
template <typename C, typename Pred>
constexpr bool c_any_of(C&& c, Pred&& pred) {
  return std::any_of(shim_impl::begin(c), shim_impl::end(c),
                     std::forward<Pred>(pred));
}
template <typename C>
void c_sort(C&& c) {
  std::sort(shim_impl::begin(c), shim_impl::end(c));
}
template <typename C, typename Less>
void c_sort(C&& c, Less&& less) {
  std::sort(shim_impl::begin(c), shim_impl::end(c), std::forward<Less>(less));
}
template <typename C, typename T, typename Less>
constexpr auto c_lower_bound(C&& c, const T& value, Less&& less) {
  return std::lower_bound(shim_impl::begin(c), shim_impl::end(c), value,
                          std::forward<Less>(less));
}
template <typename C, typename T>
constexpr auto c_lower_bound(C&& c, const T& value) {
  return std::lower_bound(shim_impl::begin(c), shim_impl::end(c), value);
}
template <typename C, typename T, typename Less>
constexpr auto c_upper_bound(C&& c, const T& value, Less&& less) {
  return std::upper_bound(shim_impl::begin(c), shim_impl::end(c), value,
                          std::forward<Less>(less));
}
template <typename C, typename T>
constexpr auto c_upper_bound(C&& c, const T& value) {
  return std::upper_bound(shim_impl::begin(c), shim_impl::end(c), value);
}
template <typename C, typename Pred>
constexpr auto c_adjacent_find(C&& c, Pred&& pred) {
  return std::adjacent_find(shim_impl::begin(c), shim_impl::end(c),
                            std::forward<Pred>(pred));
}
template <typename C, typename T>
constexpr auto c_find(C&& c, const T& value) {
  return std::find(shim_impl::begin(c), shim_impl::end(c), value);
}
template <typename C, typename Pred>
constexpr auto c_find_if(C&& c, Pred&& pred) {
  return std::find_if(shim_impl::begin(c), shim_impl::end(c),
                      std::forward<Pred>(pred));
}
template <typename C, typename T>
void c_fill(C& c, const T& value) {
  std::fill(std::begin(c), std::end(c), value);
}
template <typename From, typename To>
void c_copy(const From& from, To&& to) {
  std::copy(std::begin(from), std::end(from), std::begin(to));
}
}  // namespace absl
#endif
