namespace SwarmDownload.Application.Ice;

/// <summary>
/// Carries the ICE transport policy and server list the browser uses to configure WebRTC.
/// </summary>
public sealed record IceAccess(string IceTransportPolicy, IceServer[] IceServers);
