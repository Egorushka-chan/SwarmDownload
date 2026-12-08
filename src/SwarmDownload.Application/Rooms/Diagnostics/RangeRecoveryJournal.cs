using SwarmDownload.Domain.Rooms.Work;

namespace SwarmDownload.Application.Rooms.Diagnostics;

/// <summary>
/// Matches ranges left by disconnected participants to replacement leases and reports when the first
/// recovered block is committed.
/// </summary>
internal sealed class RangeRecoveryJournal(
    Action<RangeLease, RangeLease, long, long> reassigned, Action<RangeLease> continued) : IRangeWorkObserver
{
    private readonly List<RangeLease> unassigned = [];
    private readonly HashSet<Guid> awaitingProgress = [];

    public void Disconnected(RangeLease remaining) => unassigned.Add(remaining);

    public void Released(RangeLease lease) => awaitingProgress.Remove(lease.Id);

    public void Assigned(RangeLease lease)
    {
        for (int i = unassigned.Count - 1; i >= 0; i--)
        {
            var previous = unassigned[i];
            long first = Math.Max(lease.FirstBlock, previous.FirstBlock);
            long end = Math.Min(lease.EndBlock, previous.EndBlock);
            if (first >= end) continue;

            reassigned(lease, previous, first, end);
            awaitingProgress.Add(lease.Id);
            unassigned.RemoveAt(i);
            // A reassignment can cover just part of the range left by a disconnected participant.
            if (previous.FirstBlock < first) unassigned.Add(previous with { EndBlock = first });
            if (end < previous.EndBlock) unassigned.Add(previous with { FirstBlock = end });
        }
    }

    public void Committed(RangeLease lease)
    {
        // Report continuation once, after the first successful commit on the replacement lease.
        if (awaitingProgress.Remove(lease.Id)) continued(lease);
    }
}
