// Shim: nullability annotations are compile-time no-ops in the standalone
// build.
#ifndef SIM_SHIM_ABSL_BASE_NULLABILITY_H_
#define SIM_SHIM_ABSL_BASE_NULLABILITY_H_
#define absl_nonnull
#define absl_nullable
#define absl_nullability_impl
#define ABSL_NULLABILITY_COMPATIBLE
#endif
