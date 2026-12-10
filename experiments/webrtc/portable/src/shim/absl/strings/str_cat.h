// Shim: absl::StrCat subset used by the standalone build.
#ifndef SIM_SHIM_ABSL_STRINGS_STR_CAT_H_
#define SIM_SHIM_ABSL_STRINGS_STR_CAT_H_
#include <sstream>
#include <string>
#include <string_view>
#include <utility>
namespace absl {
namespace shim_impl {
inline void AppendPiece(std::string& out, std::string_view piece) {
  out.append(piece);
}
template <typename T,
          typename = std::enable_if_t<std::is_arithmetic_v<T>>>
void AppendPiece(std::string& out, T value) {
  std::ostringstream os;
  os << value;
  out.append(os.str());
}
inline void AppendAll(std::string&) {}
template <typename First, typename... Rest>
void AppendAll(std::string& out, First&& first, Rest&&... rest) {
  AppendPiece(out, std::forward<First>(first));
  AppendAll(out, std::forward<Rest>(rest)...);
}
}  // namespace shim_impl
template <typename... Args>
std::string StrCat(Args&&... args) {
  std::string out;
  shim_impl::AppendAll(out, std::forward<Args>(args)...);
  return out;
}
}  // namespace absl
#endif
