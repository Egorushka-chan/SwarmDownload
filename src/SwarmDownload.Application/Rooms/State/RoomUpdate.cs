namespace SwarmDownload.Application.Rooms.State;

/// <summary>
/// Pairs a new room snapshot with the connection IDs that should receive it.
/// </summary>
public sealed record RoomUpdate(RoomSnapshot Room, string[] Connections);
