using System.Security.Cryptography;
using System.Text;

namespace SwarmDownload.Server.Rooms;

internal sealed record IceServer(string[] Urls, string Username, string Credential);
internal sealed record IceAccess(string IceTransportPolicy, IceServer[] IceServers);

internal sealed class RoomAccess(IConfiguration configuration, TimeProvider clock)
{
    private readonly string? secret = configuration["Turn:Secret"];
    private readonly string[] urls = (configuration["Turn:Urls"] ?? "").Split(',',
        StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
    private readonly bool relayOnly = configuration.GetValue<bool>("Turn:RelayOnly");

    public void CheckOwnerKey(string? key)
    {
        var configured = configuration["Rooms:OwnerKey"];
        if (string.IsNullOrWhiteSpace(configured))
            throw new RoomException("Сервис не настроен для создания комнат.");

        if (key is null || !CryptographicOperations.FixedTimeEquals(Digest(key), Digest(configured)))
            throw new RoomException("Неверный ключ владельца.");
    }

    public void CheckIceSettings()
    {
        if (relayOnly && (string.IsNullOrWhiteSpace(secret) || urls.Length == 0))
            throw new RoomException("Для режима TURN укажите адрес и секрет Coturn.");
    }

    public IceAccess GetIceAccess(Guid participant)
    {
        if (string.IsNullOrWhiteSpace(secret) || urls.Length == 0)
            return new IceAccess("all", []);

        string username = $"{clock.GetUtcNow().AddHours(1).ToUnixTimeSeconds()}:{participant:N}";
        byte[] hmac = HMACSHA1.HashData(Encoding.UTF8.GetBytes(secret), Encoding.UTF8.GetBytes(username));
        return new IceAccess(relayOnly ? "relay" : "all", [new IceServer(urls, username, Convert.ToBase64String(hmac))]);
    }

    public string ResumeProof(Guid room, Guid participant, string slot)
    {
        var key = configuration["Rooms:OwnerKey"];
        if (string.IsNullOrWhiteSpace(key))
            throw new RoomException("Сервис не настроен для восстановления комнаты.");
        return Convert.ToHexString(HMACSHA256.HashData(Digest(key), Encoding.UTF8.GetBytes($"resume:{room:N}:{participant:N}:{slot}")));
    }

    public void CheckResumeProof(Guid room, Guid participant, string slot, string proof)
    {
        if (slot is not ("A" or "B" or "C") ||
            !CryptographicOperations.FixedTimeEquals(Digest(proof), Digest(ResumeProof(room, participant, slot))))
            throw new RoomException("Билет восстановления недействителен.");
    }

    private static byte[] Digest(string value) => SHA256.HashData(Encoding.UTF8.GetBytes(value));
}
