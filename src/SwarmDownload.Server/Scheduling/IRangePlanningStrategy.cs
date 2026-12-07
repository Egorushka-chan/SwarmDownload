namespace SwarmDownload.Server.Scheduling;

/// <summary>Proposes an HTTP assignment from a room snapshot. The coordinator owns assignment commits.</summary>
public interface IRangePlanningStrategy
{
    RangeAssignment? Propose(PlanningSnapshot snapshot);
    Guid? FindDonor(ParticipantCapacity recipient, IReadOnlyList<ActiveRange> active, int blockSize);
}

public sealed record PlanningSnapshot(
    long FileLength,
    int BlockSize,
    IReadOnlyList<BlockRange> AvailableWork,
    IReadOnlyList<ParticipantCapacity> EligibleParticipants);

/// <summary>Zero-based, contiguous block numbers. Count includes the first block.</summary>
public readonly record struct BlockRange(long FirstBlock, long Count);

public sealed record ParticipantCapacity(Guid ParticipantId, double? SourceBytesPerSecond);

public sealed record RangeAssignment(Guid ParticipantId, BlockRange Blocks);

public sealed record ActiveRange(Guid ParticipantId, long RemainingBytes, double BytesPerSecond);
