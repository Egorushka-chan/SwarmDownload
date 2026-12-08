namespace SwarmDownload.Application.Ice;

/// <summary>
/// Validates the configured ICE policy and provides the settings and credentials a participant needs
/// to establish WebRTC connections.
/// </summary>
public interface IIceAccessProvider
{
    /// <summary>Checks that the configured ICE policy can be offered before admitting a participant.</summary>
    /// <exception cref="SwarmDownload.Domain.Rooms.RoomException">Relay-only mode lacks a TURN address or secret.</exception>
    void ValidateSettings();

    /// <summary>Provides the ICE policy and any server credentials for the specified participant.</summary>
    IceAccess GetAccess(Guid participant);
}
