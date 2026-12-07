namespace SwarmDownload.Server.Rooms;

internal sealed class RangeRecoveryJournal(
    Action<RangeLease, RangeLease, long, long> reassigned, Action<RangeLease> continued)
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
            if (previous.FirstBlock < first) unassigned.Add(previous with { EndBlock = first });
            if (end < previous.EndBlock) unassigned.Add(previous with { FirstBlock = end });
        }
    }

    public void Committed(RangeLease lease)
    {
        if (awaitingProgress.Remove(lease.Id)) continued(lease);
    }
}
