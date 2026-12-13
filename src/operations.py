"""Hourly automation. Run only with the restricted writer credential."""
from src import issue, pgstore, weather_live


def main():
    with pgstore.connect() as conn:
        result = issue.run(conn)
    print("New experimental batches:", result["issued"], "Archive through:", result["archive_end"])
    with pgstore.connect() as conn:
        if not weather_live.collect(conn):
            print("::warning::Weather snapshot unavailable")


if __name__ == "__main__":
    main()
