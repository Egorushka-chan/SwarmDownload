namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Sizes HTTP assignments using observed download speeds and proposes a handoff when it can shorten
/// the room's download.
/// </summary>
public sealed class AdaptiveRangePlanning(bool enableHandoffs) : IRangePlanningStrategy
{
    public RangeAssignment? Propose(PlanningSnapshot snapshot)
    {
        if (snapshot.AvailableWork.Count == 0 || snapshot.EligibleParticipants.Count == 0)
            return null;

        var recipient = snapshot.EligibleParticipants[0];
        var available = snapshot.AvailableWork[0];
        // Aim for six seconds of work, within the bounds for request size and reassignment latency.
        double blocks = (recipient.SourceBytesPerSecond ?? snapshot.BlockSize / 3.0) * 6 / snapshot.BlockSize;
        long count = (long)Math.Clamp(Math.Round(blocks), 2, 8);
        return new RangeAssignment(recipient.ParticipantId, available with { Count = Math.Min(available.Count, count) });
    }

    public Guid? FindDonor(ParticipantCapacity recipient, IReadOnlyList<ActiveRange> active, int blockSize)
    {
        if (!enableHandoffs || recipient.SourceBytesPerSecond is not { } recipientSpeed)
            return null;

        Guid? donor = null;
        double best = 1;
        foreach (var range in active)
        {
            if (range.RemainingBytes <= blockSize) continue;
            // The donor finishes its in-flight block before handing off the suffix.
            double suffix = range.RemainingBytes - blockSize;
            double gain = suffix / range.BytesPerSecond - suffix / recipientSpeed;
            double completion = range.RemainingBytes / range.BytesPerSecond;
            double competing = active.Where(other => other.ParticipantId != range.ParticipantId)
                .Select(other => other.RemainingBytes / other.BytesPerSecond)
                .DefaultIfEmpty().Max();
            // Cap the gain by how much earlier the last active range could finish.
            double improvement = Math.Min(gain, completion - competing);
            if (improvement < best) continue;
            best = improvement;
            donor = range.ParticipantId;
        }
        return donor;
    }
}
