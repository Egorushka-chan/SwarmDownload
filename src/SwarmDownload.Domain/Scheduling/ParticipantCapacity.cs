namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Carries a participant's identity and estimated HTTP throughput so the planner can size or hand off
/// an assignment.
/// </summary>
public sealed record ParticipantCapacity(Guid ParticipantId, double? SourceBytesPerSecond);
