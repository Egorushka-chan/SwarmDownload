using SwarmDownload.Domain.Scheduling;

namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Tracks held blocks and HTTP leases, applies the range strategy, and returns unfinished work to
/// planning when needed.
/// </summary>
public sealed class RoomWork(IRangePlanningStrategy strategy, IRangeWorkObserver observer)
{
    private readonly Dictionary<Guid, ParticipantWork> clients = [];
    private readonly Dictionary<Guid, RangeJob> jobs = [];
    // A block returns to the available set when its last connected holder leaves.
    private readonly Dictionary<long, int> holders = [];
    public bool PlanningPaused { get; set; }

    public RangeLease[] Assignments => jobs.Values.Select(job => job.Lease).ToArray();

    public double? ActiveHttpSpeed(Guid id) =>
        jobs.TryGetValue(id, out var job) && job.Next < job.Lease.EndBlock
            ? clients[id].Speed : 0;

    public void Begin(Guid id, SourceLayout source, long[] saved, double speed)
    {
        Restore(id, source, new WorkRecovery(saved, [], speed, true, null, null));
        Plan(source);
    }

    public void Restore(Guid id, SourceLayout source, WorkRecovery recovery)
    {
        if (clients.ContainsKey(id)) throw new RoomException("Загрузка уже запущена.");
        if (recovery.Saved.Concat(recovery.Rejected).Any(index => index < 0 || index >= Count(source)))
            throw new RoomException("Некорректный сохранённый блок.");
        if (recovery.Range is { } range && (!recovery.SourceAvailable || range.NextBlock < 0 ||
            range.EndBlock <= range.NextBlock || range.EndBlock > Count(source)))
            throw new RoomException("Некорректное восстанавливаемое HTTP-назначение.");
        var client = new ParticipantWork { SourceAvailable = recovery.SourceAvailable };
        clients.Add(id, client);
        Observe(client, recovery.Speed);
        client.Rejected.UnionWith(recovery.Rejected);
        foreach (long index in recovery.Saved) Hold(client, index);
        // A restored HTTP range must still be free of other leases and known copies.
        if (recovery.Range is { } running &&
            !jobs.Values.Any(job => running.NextBlock < job.Lease.EndBlock && job.Next < running.EndBlock) &&
            !holders.Keys.Any(index => running.NextBlock <= index && index < running.EndBlock))
        {
            var lease = new RangeLease(running.Id, id, running.NextBlock, running.EndBlock, false);
            jobs.Add(id, new RangeJob(lease));
            observer.Assigned(lease);
        }
    }

    public void ContinuePlanning(SourceLayout? source)
    {
        PlanningPaused = false;
        if (source is not null) Plan(source);
    }

    public void CommitHttp(Guid id, SourceLayout source, Guid lease, long index, double speed)
    {
        var job = RequireJob(id, lease);
        if (index != job.Next || index >= job.Lease.EndBlock)
            throw new RoomException("Блок вне текущего HTTP-назначения.");

        var client = clients[id];
        // A rejected block advances the HTTP stream while leaving the block available for recovery.
        if (!client.Rejected.Contains(index))
        {
            Hold(client, index);
            observer.Committed(job.Lease);
        }
        Observe(client, speed);
        job.Next++;
        Plan(source);
    }

    public void CommitPeer(Guid id, SourceLayout source, long index)
    {
        if (!clients.TryGetValue(id, out var client) || index < 0 || index >= Count(source))
            throw new RoomException("Некорректный блок WebRTC.");
        Hold(client, index);
    }

    public void RejectBlock(Guid id, SourceLayout source, long index, Guid? unstartedLease)
    {
        if (!clients.TryGetValue(id, out var client) || index < 0 || index >= Count(source))
            throw new RoomException("Некорректный отклонённый блок.");
        client.Rejected.Add(index);
        if (jobs.TryGetValue(id, out var job) && job.Next <= index && index < job.Lease.EndBlock)
        {
            if (job.Lease.Id == unstartedLease)
                ReleaseJob(id);
            else if (!job.Lease.StopRequested)
                job.Lease = job.Lease with { StopRequested = true };
        }
        Plan(source);
    }

    public void SetSourceAvailability(Guid id, SourceLayout source, bool available, double speed)
    {
        if (!clients.TryGetValue(id, out var client))
            throw new RoomException("Загрузка ещё не запущена.");
        client.SourceAvailable = available;
        if (available)
            Observe(client, speed);
        else
            ReleaseAssignments(id);
        Plan(source);
    }

    public void End(Guid id, SourceLayout source, Guid lease)
    {
        var job = RequireJob(id, lease);
        if (job.Next < job.Lease.EndBlock && !job.Lease.StopRequested)
            throw new RoomException("HTTP-назначение ещё не выполнено.");

        ReleaseJob(id);
        // The donor's last commit fixes the starting block for the recipient.
        if (job.Recipient is { } recipient && clients.ContainsKey(recipient) &&
            job.Next < job.Lease.EndBlock)
            Assign(recipient, job.Next, job.Lease.EndBlock);
        Plan(source);
    }

    public void Leave(Guid id, SourceLayout? source)
    {
        ReleaseAssignments(id);
        if (!clients.Remove(id, out var client)) return;
        foreach (long index in client.Held)
        {
            if (holders[index] == 1) holders.Remove(index);
            else holders[index]--;
        }
        if (source is not null) Plan(source);
    }

    public RangeLease? Remaining(Guid id) =>
        jobs.TryGetValue(id, out var job) && job.Next < job.Lease.EndBlock
            ? job.Lease with { FirstBlock = job.Next } : null;

    private void ReleaseAssignments(Guid id)
    {
        ReleaseJob(id);
        foreach (var job in jobs.Values.Where(job => job.Recipient == id)) job.Recipient = null;
    }

    private void ReleaseJob(Guid id)
    {
        if (jobs.Remove(id, out var job)) observer.Released(job.Lease);
    }

    private RangeJob RequireJob(Guid id, Guid lease) =>
        jobs.TryGetValue(id, out var job) && job.Lease.Id == lease
            ? job : throw new RoomException("HTTP-назначение больше не действует.");

    private void Hold(ParticipantWork client, long index)
    {
        if (client.Held.Add(index)) holders[index] = holders.GetValueOrDefault(index) + 1;
    }

    private static void Observe(ParticipantWork client, double speed)
    {
        if (double.IsFinite(speed) && speed is > 0 and <= 100_000_000_000)
            client.Speed = client.Speed is { } previous ? previous * .7 + speed * .3 : speed;
    }

    private void Plan(SourceLayout source)
    {
        if (PlanningPaused) return;
        foreach (var (id, client) in clients)
        {
            if (!client.SourceAvailable || jobs.ContainsKey(id) || jobs.Values.Any(job => job.Recipient == id)) continue;
            var capacity = new ParticipantCapacity(id, client.Speed);
            var available = Available(source, client);
            if (strategy.Propose(new PlanningSnapshot(source.Size, SourceLayout.BlockSize, available, [capacity])) is { } assignment)
            {
                Assign(assignment.ParticipantId, assignment.Blocks.FirstBlock,
                    assignment.Blocks.FirstBlock + assignment.Blocks.Count);
                continue;
            }

            var active = jobs.Values.Where(job => !job.Lease.StopRequested && clients[job.Lease.ParticipantId].Speed.HasValue &&
                    !client.Rejected.Any(index => job.Next <= index && index < job.Lease.EndBlock))
                .Select(job => new ActiveRange(job.Lease.ParticipantId,
                    Math.Max(0, Math.Min(source.Size, job.Lease.EndBlock * SourceLayout.BlockSize) -
                        job.Next * SourceLayout.BlockSize), clients[job.Lease.ParticipantId].Speed!.Value)).ToArray();
            if (strategy.FindDonor(capacity, active, SourceLayout.BlockSize) is { } donor)
            {
                var job = jobs[donor];
                job.Recipient = id;
                job.Lease = job.Lease with { StopRequested = true };
            }
        }
    }

    private void Assign(Guid id, long first, long end)
    {
        var lease = new RangeLease(Guid.NewGuid(), id, first, end, false);
        jobs.Add(id, new RangeJob(lease));
        observer.Assigned(lease);
    }

    private List<BlockRange> Available(SourceLayout source, ParticipantWork client)
    {
        // Find gaps between held blocks, uncommitted leases and blocks outside normal HTTP planning.
        IEnumerable<BlockRange> occupied = holders.Keys.Concat(client.Rejected).Select(index => new BlockRange(index, 1))
            .Concat(jobs.Values.Select(job => new BlockRange(job.Next, job.Lease.EndBlock - job.Next)))
            .Append(new BlockRange(0, 1));
        if (source.ControlBlock is { } control) occupied = occupied.Append(new BlockRange(control, 1));

        List<BlockRange> gaps = [];
        long next = 0;
        foreach (var range in occupied.OrderBy(range => range.FirstBlock))
        {
            if (range.FirstBlock > next) gaps.Add(new BlockRange(next, range.FirstBlock - next));
            next = Math.Max(next, range.FirstBlock + range.Count);
        }
        if (next < Count(source)) gaps.Add(new BlockRange(next, Count(source) - next));
        return gaps;
    }

    private static long Count(SourceLayout source) => (source.Size - 1) / SourceLayout.BlockSize + 1;
}
