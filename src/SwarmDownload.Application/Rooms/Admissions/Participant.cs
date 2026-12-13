namespace SwarmDownload.Application.Rooms.Admissions;

/// <summary>
/// Describes a room participant's identity, source verification, HTTP speed, and optional completed
/// file hash.
/// </summary>
public sealed record Participant(Guid Id, string Name, string Slot, bool SourceVerified, string? Digest = null,
    double? HttpBytesPerSecond = null, CopyProgress? Progress = null);
