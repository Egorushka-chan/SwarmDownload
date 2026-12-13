using SwarmDownload.Domain.Rooms;

namespace SwarmDownload.Application.Rooms.Admissions;

/// <summary>Receiver-reported presentation data. Never used for scheduling or integrity decisions.</summary>
public sealed record CopyProgress(long HttpBytes, long PeerBytes, Dictionary<Guid, long> Contributors,
    Guid[] Receiving, bool HttpActive, string Stage, string? Phase = null, long Processed = 0, string? Issue = null)
{
    internal void Validate(Guid receiver, long size)
    {
        if (HttpBytes < 0 || PeerBytes < 0 || PeerBytes > size || HttpBytes > size - PeerBytes ||
            Processed < 0 || Processed > size || (Phase is null && Processed != 0) ||
            (Phase is not null && (Stage != "saving" || Phase is not ("assembly" or "verification"))) ||
            Issue is not (null or "source" or "integrity" or "storage" or "transfer") ||
            Contributors is null || Receiving is null || Receiving.Length > 2 ||
            Receiving.Any(id => id == receiver || id == Guid.Empty) ||
            Stage is not ("checking-source" or "downloading" or "saving" or "completed" or "failed") ||
            (Stage is "saving" or "completed" && HttpBytes + PeerBytes != size))
            throw new RoomException("Некорректный прогресс копии.");

        var remaining = PeerBytes;
        foreach (var (sender, bytes) in Contributors)
        {
            if (sender == receiver || sender == Guid.Empty || bytes <= 0 || bytes > remaining)
                throw new RoomException("Некорректный вклад отправителя.");
            remaining -= bytes;
        }
    }
}
