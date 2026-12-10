// Shim replacement for api/sequence_checker.h: single-threaded simulation.
#ifndef SIM_SHIM_API_SEQUENCE_CHECKER_H_
#define SIM_SHIM_API_SEQUENCE_CHECKER_H_
#include "rtc_base/synchronization/sequence_checker_internal.h"
#include "rtc_base/thread_annotations.h"
namespace webrtc {
class SequenceChecker {
 public:
  bool IsCurrent() const { return true; }
  void Detach() {}
};
#define RTC_DCHECK_RUN_ON(call_site) (void)(call_site)
}  // namespace webrtc
#endif
