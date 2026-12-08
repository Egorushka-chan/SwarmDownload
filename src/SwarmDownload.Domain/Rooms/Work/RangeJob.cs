namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Tracks an active HTTP lease, the next block to commit, and the participant selected to take over
/// the remaining work, if any.
/// </summary>
internal sealed class RangeJob(RangeLease lease)
{
    public RangeLease Lease { get; set; } = lease;
    public long Next { get; set; } = lease.FirstBlock;
    public Guid? Recipient { get; set; }
}
