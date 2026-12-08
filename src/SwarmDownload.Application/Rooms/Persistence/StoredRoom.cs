using SwarmDownload.Domain.Rooms;

namespace SwarmDownload.Application.Rooms.Persistence;

/// <summary>
/// Carries the room ID, reference hash, source metadata, and expiry that persist across server restarts.
/// </summary>
public sealed record StoredRoom(Guid Id, string? Reference, SourceLayout? Source, DateTime? ExpiresAt);
