using Microsoft.EntityFrameworkCore;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Maps the room storage model to PostgreSQL so EF Core can read and write the deployed rooms schema.
/// </summary>
internal sealed class RoomDbContext(DbContextOptions<RoomDbContext> options) : DbContext(options)
{
    public DbSet<RoomRow> Rooms => Set<RoomRow>();

    protected override void OnModelCreating(ModelBuilder model)
    {
        // Preserve the schema used by deployed volumes and their existing invitation IDs.
        var room = model.Entity<RoomRow>();
        room.ToTable("rooms");
        room.HasKey(row => row.Id).HasName("rooms_pkey");
        room.Property(row => row.Id).HasColumnName("id").ValueGeneratedNever();
        room.Property(row => row.ReferenceHash).HasColumnName("reference_hash");
        room.Property(row => row.FileSize).HasColumnName("file_size");
        room.Property(row => row.FirstHash).HasColumnName("first_hash");
        room.Property(row => row.ControlBlock).HasColumnName("control_block");
        room.Property(row => row.ControlHash).HasColumnName("control_hash");
        room.Property(row => row.ExpiresAt).HasColumnName("expires_at");
    }
}
