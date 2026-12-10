// Shim for the dcsctp standalone simulation build (not part of SwarmDownload).
// absl::string_view is API-compatible with std::string_view for the subset
// used by net/dcsctp at revision fb1c41a93d92d4188f068f437d80ef2c4b50c3a9.
#ifndef SIM_SHIM_ABSL_STRINGS_STRING_VIEW_H_
#define SIM_SHIM_ABSL_STRINGS_STRING_VIEW_H_
#include <string_view>
namespace absl {
using string_view = std::string_view;
}
#endif
