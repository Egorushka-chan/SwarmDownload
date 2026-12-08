namespace SwarmDownload.Server.Rooms.Diagnostics;

/// <summary>
/// Carries the room and participant correlation IDs shared by server logs and client diagnostics.
/// </summary>
internal sealed record DiagnosticIds(string RoomId, string ParticipantId);
