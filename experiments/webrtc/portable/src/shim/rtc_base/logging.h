// Shim replacement for rtc_base/logging.h in the standalone dcsctp simulation
// build. Provides the RTC_LOG / RTC_DLOG macro family with a stderr sink and a
// runtime severity filter, so the dcsctp internals can be observed during the
// experiment.
#ifndef SIM_SHIM_RTC_BASE_LOGGING_H_
#define SIM_SHIM_RTC_BASE_LOGGING_H_
#include <cstdio>
#include <mutex>
#include <sstream>
#include <string>
namespace webrtc {
enum LoggingSeverity : int {
  LS_SENSITIVE = 0,
  LS_VERBOSE = 1,
  LS_INFO = 2,
  LS_WARNING = 3,
  LS_ERROR = 4,
  LS_NONE = 5,
};

// Runtime verbosity switch shared by the whole simulation process.
inline int& LoggingLevel() {
  static int level = LS_WARNING;
  return level;
}

// Optional JSONL sink (set by the simulation harness) that mirrors every log
// line into the event stream. Declared before LogMessage, defined below.
inline std::FILE*& LogSinkFile();

class LogMessage {
 public:
  LogMessage(const char* file, int line, LoggingSeverity severity)
      : severity_(severity), enabled_(severity >= LoggingLevel()) {
    if (enabled_) {
      static const char* names[] = {"V", "V", "I", "W", "E"};
      buf_ += '[';
      buf_ += names[severity];
      buf_ += "] ";
    }
  }
  ~LogMessage() {
    if (enabled_) {
      static std::mutex mu;
      std::lock_guard<std::mutex> lock(mu);
      std::fprintf(stderr, "%s\n", buf_.c_str());
      std::fflush(stderr);
      if (LogSinkFile() != nullptr) {
        std::fprintf(LogSinkFile(), "{\"log\":\"%s\"}\n", buf_.c_str());
        std::fflush(LogSinkFile());
      }
    }
  }
  template <typename T>
  LogMessage& operator<<(const T& value) {
    if (enabled_) {
      std::ostringstream os;
      os << value;
      buf_ += os.str();
    }
    return *this;
  }
  // For pointer/stream manipulators safety.
  LogMessage& operator<<(std::ostream& (*manip)(std::ostream&)) {
    return *this;
  }

 private:
  LoggingSeverity severity_;
  bool enabled_;
  std::string buf_;
};

// Optional JSONL sink (set by the simulation harness) that mirrors every log
// line into the event stream.
inline std::FILE*& LogSinkFile() {
  static std::FILE* sink = nullptr;
  return sink;
}
inline bool LogCheckLevel(LoggingSeverity severity) {
  return severity >= LoggingLevel();
}
}  // namespace webrtc

#define RTC_LOG_V(sev) RTC_LOG_LINE(__FILE__, __LINE__, sev)
#define RTC_LOG_ENABLED(sev) (::webrtc::LogCheckLevel(sev))
#define RTC_LOG_CHECK_LEVEL(sev) ::webrtc::LogCheckLevel(sev)
#define RTC_LOG_CHECK_LEVEL_V() RTC_LOG_CHECK_LEVEL(::webrtc::LS_VERBOSE)
#define RTC_LOGGED_LAST_LINE ""

// The logging macros: only evaluate the stream object when the level is on,
// so the simulation can run fast with LS_WARNING and verbose on demand.
#define RTC_LOG_LINE(file, line, sev)                                        \
  if (!::webrtc::LogCheckLevel(sev)) {                                       \
  } else                                                                     \
    ::webrtc::LogMessage(file, line, sev)
#define RTC_LOG(sev) RTC_LOG_LINE(__FILE__, __LINE__, ::webrtc::sev)
#define RTC_LOG_IF(sev, condition) \
  if (!(condition) || !::webrtc::LogCheckLevel(::webrtc::sev)) { \
  } else                                                         \
    ::webrtc::LogMessage(__FILE__, __LINE__, ::webrtc::sev)
#define RTC_LOG_V_IMPL(sev) RTC_LOG(sev)
#define RTC_DLOG(sev) RTC_LOG(sev)
#define RTC_DLOG_IF(sev, condition) RTC_LOG_IF(sev, condition)
#define RTC_DLOG_IS_ON 1
#define RTC_LOG_F(sev) RTC_LOG(sev) << __func__ << ": "
#define RTC_LOG_IF_F(sev, condition) RTC_LOG_IF(sev, condition)
#define RTC_DLOG_F(sev) RTC_LOG_F(sev)
#define RTC_DLOG_IF_F(sev, condition) RTC_LOG_IF_F(sev, condition)
#define RTC_LOG_E(sev) RTC_LOG(sev)
#define RTC_LOG_ERRNO_EX(sev, err) RTC_LOG(sev)
#define RTC_LOG_ERRNO(sev) RTC_LOG(sev)
#define RTC_LOG_ERR_EX(sev, err) RTC_LOG(sev)
#define RTC_LOG_ERR(sev) RTC_LOG(sev)
#define RTC_LOG_GLE_EX(sev, err) RTC_LOG(sev)
#define RTC_LOG_GLE(sev) RTC_LOG(sev)
#define RTC_LOG_T(sev, tag) RTC_LOG(sev)
#define RTC_LOG_T_F(sev) RTC_LOG_F(sev)
#define RTC_LOG_TAG(tag) ""
#define RTC_EAT_STREAM_PARAMETERS (void)0
#define RTC_EAT_STREAM_PARAMETERS_OP(op, a, b) (void)((a) op (b))
#define RTC_DLOG_EAT_STREAM_PARAMS (void)0
#define RTC_DISABLE_LOGGING (void)0
#endif
