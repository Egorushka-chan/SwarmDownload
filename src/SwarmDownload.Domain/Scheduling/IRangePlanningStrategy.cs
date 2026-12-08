namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Defines how to propose an HTTP assignment from available work and identify a running range that
/// could be handed off.
/// </summary>
public interface IRangePlanningStrategy
{
    /// <summary>Chooses an eligible participant and a free block range using the planning snapshot.</summary>
    /// <returns>An assignment proposal, or <see langword="null"/> when no assignment can be made.</returns>
    RangeAssignment? Propose(PlanningSnapshot snapshot);

    /// <summary>Looks for active HTTP work that the recipient could finish sooner after a handoff.</summary>
    /// <returns>The current assignee's ID, or <see langword="null"/> if there is no suitable handoff.</returns>
    Guid? FindDonor(ParticipantCapacity recipient, IReadOnlyList<ActiveRange> active, int blockSize);
}
