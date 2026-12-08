using System.Security.Cryptography;
using System.Text;
using SwarmDownload.Domain.Rooms;

namespace SwarmDownload.Server.Rooms.Access;

/// <summary>
/// Checks the owner key before room creation and signs and verifies recovery proofs that bind
/// returning participants to their room and slot.
/// </summary>
internal sealed class RoomAccess(IConfiguration configuration)
{
    public void CheckOwnerKey(string? key)
    {
        var configured = configuration["Rooms:OwnerKey"];
        if (string.IsNullOrWhiteSpace(configured))
            throw new RoomException("Сервис не настроен для создания комнат.");

        if (key is null || !CryptographicOperations.FixedTimeEquals(Digest(key), Digest(configured)))
            throw new RoomException("Неверный ключ владельца.");
    }

    // Bind a resume proof to the original room, participant and slot across restarts.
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
