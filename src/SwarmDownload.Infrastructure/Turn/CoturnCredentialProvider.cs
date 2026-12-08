using System.Security.Cryptography;
using System.Text;
using Microsoft.Extensions.Configuration;
using SwarmDownload.Application.Ice;
using SwarmDownload.Domain.Rooms;

namespace SwarmDownload.Infrastructure.Turn;

/// <summary>
/// Checks TURN settings and issues time-limited Coturn credentials so browsers can relay WebRTC
/// traffic.
/// </summary>
public sealed class CoturnCredentialProvider(IConfiguration configuration, TimeProvider clock) : IIceAccessProvider
{
    private readonly string? secret = configuration["Turn:Secret"];
    private readonly string[] urls = (configuration["Turn:Urls"] ?? "").Split(',',
        StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
    private readonly bool relayOnly = bool.Parse(configuration["Turn:RelayOnly"] ?? "false");

    public void ValidateSettings()
    {
        if (relayOnly && (string.IsNullOrWhiteSpace(secret) || urls.Length == 0))
            throw new RoomException("Для режима TURN укажите адрес и секрет Coturn.");
    }

    public IceAccess GetAccess(Guid participant)
    {
        if (string.IsNullOrWhiteSpace(secret) || urls.Length == 0)
            return new IceAccess("all", []);

        // Coturn validates the expiry embedded in the signed username.
        string username = $"{clock.GetUtcNow().AddHours(1).ToUnixTimeSeconds()}:{participant:N}";
        byte[] hmac = HMACSHA1.HashData(Encoding.UTF8.GetBytes(secret), Encoding.UTF8.GetBytes(username));
        return new IceAccess(relayOnly ? "relay" : "all", [new IceServer(urls, username, Convert.ToBase64String(hmac))]);
    }
}
