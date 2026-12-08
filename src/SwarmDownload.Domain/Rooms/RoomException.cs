namespace SwarmDownload.Domain.Rooms;

/// <summary>
/// Signals a rejected room operation and carries a message that can be shown to the participant.
/// </summary>
public sealed class RoomException(string message) : Exception(message);
