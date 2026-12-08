namespace SwarmDownload.Application.Rooms.Admissions;

/// <summary>
/// Binds a participant to a room and a connection so room commands can be checked against the active
/// connection.
/// </summary>
public sealed record Membership(Guid RoomId, Participant Participant, string ConnectionId);
