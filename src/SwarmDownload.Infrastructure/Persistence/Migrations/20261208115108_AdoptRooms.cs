using Microsoft.EntityFrameworkCore.Migrations;

namespace SwarmDownload.Infrastructure.Persistence.Migrations;

/// <summary>
/// Records the existing rooms schema in EF Core migration history and creates the table when
/// provisioning a fresh database.
/// </summary>
public partial class AdoptRooms : Migration
{
    protected override void Up(MigrationBuilder migrationBuilder)
    {
        // Earlier servers created this table without migration history. Adopt it in place.
        migrationBuilder.Sql("""
            CREATE TABLE IF NOT EXISTS rooms (
                id uuid PRIMARY KEY,
                reference_hash text,
                file_size bigint,
                first_hash text,
                control_block bigint,
                control_hash text,
                expires_at timestamptz
            )
            """);
    }

    protected override void Down(MigrationBuilder migrationBuilder) =>
        throw new NotSupportedException("The rooms table may contain data created before EF Core migrations.");
}
