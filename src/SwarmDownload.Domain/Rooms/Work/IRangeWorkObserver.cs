namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Reports lease assignment, block commits, and lease release so the application can track
/// redistributed work.
/// </summary>
public interface IRangeWorkObserver
{
    /// <summary>Reports a granted or restored lease so the application can track the assigned range.</summary>
    void Assigned(RangeLease lease);

    /// <summary>Reports a block accepted under the lease so the application can observe download progress.</summary>
    void Committed(RangeLease lease);

    /// <summary>Reports that the lease is no longer active so the application can stop tracking it.</summary>
    void Released(RangeLease lease);
}
