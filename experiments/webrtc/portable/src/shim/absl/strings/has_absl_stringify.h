// Shim: no dcsctp core type uses AbslStringify in this build, so the trait is
// always false and the StringBuilder overload is discarded by its requires
// clause.
#ifndef SIM_SHIM_ABSL_STRINGS_HAS_ABSL_STRINGIFY_H_
#define SIM_SHIM_ABSL_STRINGS_HAS_ABSL_STRINGIFY_H_
#include <type_traits>
namespace absl {
template <typename T>
struct HasAbslStringify : std::false_type {};
}  // namespace absl
#endif
