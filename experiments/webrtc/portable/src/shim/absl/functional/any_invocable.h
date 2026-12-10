// Shim: minimal move-only AnyInvocable (libc++ in the portable zig toolchain
// does not ship std::move_only_function). Only void-returning signatures are
// instantiated in this build: AnyInvocable<void()>, AnyInvocable<void() &&>,
// AnyInvocable<void() &>.
#ifndef SIM_SHIM_ABSL_FUNCTIONAL_ANY_INVOCABLE_H_
#define SIM_SHIM_ABSL_FUNCTIONAL_ANY_INVOCABLE_H_
#include <memory>
#include <type_traits>
#include <utility>
namespace absl {
namespace shim_impl {
class InvocableCoreBase {
 public:
  virtual ~InvocableCoreBase() = default;
  virtual void Invoke() = 0;
};
template <class F>
class InvocableCore final : public InvocableCoreBase {
 public:
  explicit InvocableCore(F&& f) : f_(std::move(f)) {}
  void Invoke() override { f_(); }

 private:
  F f_;
};
class InvocableBody {
 public:
  InvocableBody() = default;
  InvocableBody(std::nullptr_t) {}
  template <class F,
            class = std::enable_if_t<
                !std::is_same_v<std::decay_t<F>, InvocableBody>>>
  InvocableBody(F&& f)
      : core_(new InvocableCore<std::decay_t<F>>(std::forward<F>(f))) {}
  InvocableBody(InvocableBody&&) = default;
  InvocableBody& operator=(InvocableBody&&) = default;
  explicit operator bool() const { return core_ != nullptr; }

 protected:
  std::unique_ptr<InvocableCoreBase> core_;
};
}  // namespace shim_impl

template <class Sig>
class AnyInvocable;

template <class... Args>
class AnyInvocable<void(Args...)> : public shim_impl::InvocableBody {
  using Base = shim_impl::InvocableBody;

 public:
  using Base::Base;
  using Base::operator=;
  void operator()(Args... args) {
    (void)sizeof...(args);
    core_->Invoke();
  }
};

template <class... Args>
class AnyInvocable<void(Args...) &&> : public shim_impl::InvocableBody {
  using Base = shim_impl::InvocableBody;

 public:
  using Base::Base;
  using Base::operator=;
  void operator()(Args... args) && {
    (void)sizeof...(args);
    core_->Invoke();
  }
  void operator()(Args... args) & {
    (void)sizeof...(args);
    core_->Invoke();
  }
};

template <class... Args>
class AnyInvocable<void(Args...) &> : public shim_impl::InvocableBody {
  using Base = shim_impl::InvocableBody;

 public:
  using Base::Base;
  using Base::operator=;
  void operator()(Args... args) & {
    (void)sizeof...(args);
    core_->Invoke();
  }
};
}  // namespace absl
#endif
