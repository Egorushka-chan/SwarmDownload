using System.Text.Json;
using SwarmDownload.Application.Rooms.State;

namespace SwarmDownload.Server.Rooms.SignalR;

/// <summary>
/// Defines the room updates and peer signaling messages that the SignalR hub can send to connected
/// browsers.
/// </summary>
public interface IRoomClient
{
    /// <summary>Sends the latest room snapshot so the browser can update its view and assigned work.</summary>
    Task RoomChanged(RoomSnapshot room);

    /// <summary>Delivers a participant's WebRTC offer, answer, or ICE candidate to the receiving browser.</summary>
    Task PeerSignal(Guid from, string kind, JsonElement payload);
}
