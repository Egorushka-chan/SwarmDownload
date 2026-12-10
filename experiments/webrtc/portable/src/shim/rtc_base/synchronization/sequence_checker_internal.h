// Shim replacement for rtc_base/synchronization/sequence_checker_internal.h:
// single-threaded simulation, every thread is "the same thread".
#ifndef SIM_SHIM_RTC_BASE_SYNCHRONIZATION_SEQUENCE_CHECKER_INTERNAL_H_
#define SIM_SHIM_RTC_BASE_SYNCHRONIZATION_SEQUENCE_CHECKER_INTERNAL_H_
#include <string>
namespace webrtc {
namespace webrtc_sequence_checker_internal {
class SequenceCheckerImpl {
 public:
  bool IsCurrent() const { return true; }
  void Detach() {}
};
}  // namespace webrtc_sequence_checker_internal
}  // namespace webrtc
#endif
