// Shim replacement for rtc_base/synchronization/mutex.h: the standalone
// simulation is single-threaded, so the mutex is a no-op.
#ifndef SIM_SHIM_RTC_BASE_SYNCHRONIZATION_MUTEX_H_
#define SIM_SHIM_RTC_BASE_SYNCHRONIZATION_MUTEX_H_
namespace webrtc {
class Mutex {
 public:
  void Lock() {}
  void Unlock() {}
  bool TryLock() { return true; }
  void AssertHeld() const {}
};
class MutexLocker {
 public:
  explicit MutexLocker(Mutex* mutex) : mutex_(*mutex) { mutex_.Lock(); }
  ~MutexLocker() { mutex_.Unlock(); }

 private:
  Mutex& mutex_;
};
}  // namespace webrtc
#endif
