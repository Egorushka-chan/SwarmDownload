namespace SwarmDownload.Application.Ice;

/// <summary>
/// Carries the URLs and temporary credentials the browser needs to connect to a TURN server.
/// </summary>
public sealed record IceServer(string[] Urls, string Username, string Credential);
