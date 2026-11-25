import csv
import os
import shutil
from datetime import datetime

# Directory settings
INPUT_DIR = "./input"    # Input directory to scan
OUTPUT_DIR = "./payouts_csv"  # Output directory to save renamed copies

# Ensure the directories exist
os.makedirs(INPUT_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)


def parse_transaction_date(file_path):
    """Reads the CSV to extract the earliest 'Transaction Date'."""
    earliest_date = None

    try:
        with open(file_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)

            # Clean header names (strip whitespace or hidden characters)
            if reader.fieldnames:
                reader.fieldnames = [name.strip() for name in reader.fieldnames]

            for row in reader:
                raw_date = row.get("Payout Date")
                if not raw_date:
                    continue

                # Common date formats - add more if your CSV uses a different structure
                parsed_dt = None
                for fmt in (
                    "%Y-%m-%d %H:%M:%S",
                    "%Y-%m-%d",
                    "%m/%d/%Y %H:%M:%S",
                    "%m/%d/%Y",
                    "%d/%m/%Y %H:%M:%S",
                    "%d/%m/%Y",
                ):
                    try:
                        parsed_dt = datetime.strptime(raw_date.strip(), fmt)
                        break
                    except ValueError:
                        pass

                if parsed_dt:
                    if earliest_date is None or parsed_dt < earliest_date:
                        earliest_date = parsed_dt

    except Exception as e:
        print(f"Error reading {file_path}: {e}")

    return earliest_date


def process_csv_files():
    # 1. Gather all CSV files from the input directory
    csv_files = [
        f for f in os.listdir(INPUT_DIR)
        if f.lower().endswith(".csv") and os.path.isfile(os.path.join(INPUT_DIR, f))
    ]

    if not csv_files:
        print(f"No CSV files found in directory: '{INPUT_DIR}'")
        return

    file_metadata = []

    # 2. Extract transaction dates
    for filename in csv_files:
        filepath = os.path.join(INPUT_DIR, filename)
        tx_date = parse_transaction_date(filepath)

        if tx_date:
            file_metadata.append({"path": filepath, "date": tx_date})
        else:
            print(f"Skipping '{filename}': No valid 'Payout Date' found.")

    # 3. Sort files chronologically by date
    file_metadata.sort(key=lambda x: x["date"])

    # Track date occurrences for the counter key (Month_Day_Year)
    date_counters = {}

    # 4. Copy and rename files to the output directory
    for order, item in enumerate(file_metadata, start=1):
        dt = item["date"]

        order_str = f"{order:02d}"    # 01, 02, 03...
        month_str = dt.strftime("%b") # Jan, Feb, Sep...
        day_str = dt.strftime("%d")   # 01, 02...
        year_str = dt.strftime("%Y")  # 2026...

        date_key = f"{month_str}_{day_str}_{year_str}"

        # Increment counter for duplicate dates
        date_counters[date_key] = date_counters.get(date_key, 0) + 1
        counter = date_counters[date_key]

        # Construct new filename: ORDER_MonthName_Day_Year_Counter.csv
        new_filename = f"{order_str}_{month_str}_{day_str}_{year_str}_{counter}.csv"
        destination_path = os.path.join(OUTPUT_DIR, new_filename)

        # Save copy to output folder
        shutil.copy2(item["path"], destination_path)
        print(f"Copied: {os.path.basename(item['path'])} -> {new_filename}")


if __name__ == "__main__":
    process_csv_files()