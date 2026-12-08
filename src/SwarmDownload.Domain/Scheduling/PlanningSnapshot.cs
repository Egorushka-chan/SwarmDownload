namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Supplies the file size, block size, available ranges, and eligible participants needed to propose
/// the next HTTP assignment.
/// </summary>
public sealed record PlanningSnapshot(
    long FileLength,
    int BlockSize,
    IReadOnlyList<BlockRange> AvailableWork,
    IReadOnlyList<ParticipantCapacity> EligibleParticipants);
