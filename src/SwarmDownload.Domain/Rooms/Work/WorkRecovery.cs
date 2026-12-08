namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Carries the blocks, source status, speed, active range, and optional full-file hash needed to
/// resume a participant's work.
/// </summary>
public sealed record WorkRecovery(
    long[] Saved, long[] Rejected, double Speed, bool SourceAvailable, RunningRange? Range, string? Digest);
