// Shim replacement for rtc_base/checks.h in the standalone dcsctp simulation
// build. Streaming-capable check macros (RTC_CHECK(cond) << msg), aborting on
// failure.
#ifndef SIM_SHIM_RTC_BASE_CHECKS_H_
#define SIM_SHIM_RTC_BASE_CHECKS_H_
#include <cstdio>
#include <cstdlib>
#include <sstream>
#include <string>
namespace webrtc {
namespace webrtc_checks_impl {
class CheckStream {
 public:
  CheckStream(bool ok, const char* file, int line, const char* expr)
      : ok_(ok), file_(file), line_(line), expr_(expr) {}
  ~CheckStream() {
    if (!ok_) {
      std::fprintf(stderr,
                   "# Fatal error in %s, line %d\n# check failed: %s %s\n",
                   file_, line_, expr_, msg_.c_str());
      std::fflush(stderr);
      std::abort();
    }
  }
  template <typename T>
  CheckStream& operator<<(const T& value) {
    if (!ok_) {
      std::ostringstream os;
      os << value;
      msg_ += os.str();
    }
    return *this;
  }

 private:
  bool ok_;
  const char* file_;
  int line_;
  const char* expr_;
  std::string msg_;
};
// Swallows `RTC_DCHECK(x) << ...` streams when DCHECKs are compiled out.
struct Eater {
  template <typename T>
  const Eater& operator<<(const T&) const {
    return *this;
  }
};
}  // namespace webrtc_checks_impl
}  // namespace webrtc

#define RTC_CHECKS_IN_WEBRTC_NAMESPACE
#define RTC_CHECK_MSG_ENABLED 1
#define RTC_DISABLE_CHECK_MSG 0
#define RTC_CHECK(condition) \
  ::webrtc::webrtc_checks_impl::CheckStream( \
      static_cast<bool>(condition), __FILE__, __LINE__, #condition)
#define RTC_CHECK_OP(name, op, a, b) \
  ::webrtc::webrtc_checks_impl::CheckStream( \
      static_cast<bool>((a) op (b)), __FILE__, __LINE__, #a " " #op " " #b)
#define RTC_CHECK_EQ(a, b) RTC_CHECK_OP(EQ, ==, a, b)
#define RTC_CHECK_NE(a, b) RTC_CHECK_OP(NE, !=, a, b)
#define RTC_CHECK_LE(a, b) RTC_CHECK_OP(LE, <=, a, b)
#define RTC_CHECK_LT(a, b) RTC_CHECK_OP(LT, <, a, b)
#define RTC_CHECK_GE(a, b) RTC_CHECK_OP(GE, >=, a, b)
#define RTC_CHECK_GT(a, b) RTC_CHECK_OP(GT, >, a, b)
#define RTC_CHECK_NOTREACHED() RTC_CHECK(false && "NOTREACHED reached")
// Chromium release builds (the builds studied in PERFORMANCE_AUDIT.md) compile
// with DCHECKs off; constexpr uses of the DCHECK family require this here too.
#define RTC_DCHECK_IS_ON 0
#define RTC_DCHECK(condition) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_EQ(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_NE(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_LE(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_LT(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_GE(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_GT(a, b) (::webrtc::webrtc_checks_impl::Eater())
#define RTC_DCHECK_NOTREACHED() (::webrtc::webrtc_checks_impl::Eater())
#define RTC_HARDENING_ASSERT(condition) RTC_CHECK(condition)
#define RTC_UNREACHABLE_CODE_HIT RTC_CHECK_NOTREACHED()
#endif
