namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Represents a contiguous sequence of zero-based block numbers for planning. Count includes the
/// first block and determines the exclusive end.
/// </summary>
public readonly record struct BlockRange(long FirstBlock, long Count);
