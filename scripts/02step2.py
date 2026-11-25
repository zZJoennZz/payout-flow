import pandas as pd
import re
import os

def merge_sales_payouts(sales_csv, payouts_folder, output_folder):
    # Load sales data
    sales_df = pd.read_csv(sales_csv)

    # Ensure column names are standardized for merging
    sales_df.rename(columns={"Order name": "Order_Number", "Sale ID": "Sales_ID", "Product type": "Category",
                             "Total sales": "Amount"}, inplace=True)

    # Ensure output folder exists
    os.makedirs(output_folder, exist_ok=True)

    # Process each payout CSV in the folder
    for payout_file in os.listdir(payouts_folder):
        if payout_file.endswith(".csv"):
            print(f"Processing file: {payout_file}")
            raw_payout_path = os.path.join(payouts_folder, payout_file)
            payout_df = pd.read_csv(raw_payout_path)
            
            payout_df.rename(columns={"Order": "Order_Number", "Payout Date": "Payout_Date", "Net": "Net_Amount",
                                     "Fee": "Fee_Amount", "Amount": "Gross_Amount",
                                     "Transaction Date": "Transaction_Date"}, inplace=True)

            # Perform a left join to include all payout transactions
            merged_df = payout_df.merge(sales_df, on="Order_Number", how="left")

            merged_df["Category"] = (
                merged_df["Category"]
                .astype(str)
                .str.strip()
                .replace({"": "Uncategorized", "nan": "Uncategorized", "None": "Uncategorized"})
            )
            merged_df["Category"] = merged_df["Category"].fillna("Uncategorized")

            # Calculate total sales per order
            sales_totals_per_order = sales_df.groupby("Order_Number")["Amount"].sum().reset_index()
            sales_totals_per_order.rename(columns={"Amount": "Sales_Total"}, inplace=True)

            # Merge this total back into merged_df
            merged_df = merged_df.merge(sales_totals_per_order, on="Order_Number", how="left")

            # Scale Amount proportionally
            merged_df["Scaled_Amount"] = merged_df.apply(
                lambda row: row["Gross_Amount"] if pd.isna(row["Sales_Total"]) or row["Sales_Total"] == 0 
                else (row["Amount"] / row["Sales_Total"]) * row["Gross_Amount"], 
                axis=1
            )
            merged_df["Scaled_Amount"] = merged_df["Scaled_Amount"].fillna(merged_df["Gross_Amount"])

            # Summarize data by Payout Date and Category
            summary_df = merged_df.groupby(["Payout_Date", "Category"]).agg({
                "Scaled_Amount": "sum"
            }).reset_index()

            # Rename column back to Amount for consistency
            summary_df.rename(columns={"Scaled_Amount": "Amount"}, inplace=True)

            # Collect order numbers for uncategorized items per payout date
            uncategorized_orders = (
                merged_df[merged_df["Category"] == "Uncategorized"]
                .groupby("Payout_Date")["Order_Number"]
                .apply(lambda x: ", ".join(x.dropna().astype(str).unique()))
                .to_dict()
            )

            # Standardize columns for the unified report structure
            summary_df["Ref_Number"] = ""
            summary_df["Fee"] = ""
            summary_df["Net"] = ""
            summary_df["Notes"] = ""

            # Populate Notes for the Uncategorized row(s)
            for idx, row in summary_df.iterrows():
                if row["Category"] == "Uncategorized":
                    p_date = row["Payout_Date"]
                    summary_df.at[idx, "Notes"] = uncategorized_orders.get(p_date, "")

            summary_df = summary_df[["Payout_Date", "Category", "Ref_Number", "Amount", "Fee", "Net", "Notes"]]

            # Calculate and append total row
            total_amount = summary_df["Amount"].sum()
            total_row = pd.DataFrame([{
                "Payout_Date": "TOTAL", 
                "Category": "", 
                "Ref_Number": "", 
                "Amount": total_amount, 
                "Fee": "",
                "Net": "",
                "Notes": ""
            }])
            
            # Blank spacer row
            spacer_row = pd.DataFrame([{
                "Payout_Date": "", 
                "Category": "", 
                "Ref_Number": "", 
                "Amount": "", 
                "Fee": "",
                "Net": "",
                "Notes": ""
            }])

            # Extract original payout totals grouped by date and reference number
            ref_col = next((col for col in payout_df.columns if col.lower() in ["reference", "ref", "payout id", "transaction id", "id"]), None)
            
            if ref_col:
                orig_summary = payout_df.groupby(["Payout_Date", ref_col]).agg({
                    "Gross_Amount": "sum",
                    "Fee_Amount": "sum",
                    "Net_Amount": "sum"
                }).reset_index()
                orig_summary.rename(columns={
                    ref_col: "Ref_Number",
                    "Gross_Amount": "Amount",
                    "Fee_Amount": "Fee",
                    "Net_Amount": "Net"
                }, inplace=True)
                orig_summary["Category"] = "Original Payout Total"
            else:
                orig_summary = payout_df.groupby("Payout_Date").agg({
                    "Gross_Amount": "sum",
                    "Fee_Amount": "sum",
                    "Net_Amount": "sum"
                }).reset_index()
                orig_summary.rename(columns={
                    "Gross_Amount": "Amount",
                    "Fee_Amount": "Fee",
                    "Net_Amount": "Net"
                }, inplace=True)
                orig_summary["Ref_Number"] = "N/A"
                orig_summary["Category"] = "Original Payout Total"
            
            orig_summary["Notes"] = ""
            orig_summary = orig_summary[["Payout_Date", "Category", "Ref_Number", "Amount", "Fee", "Net", "Notes"]]

            # Combine categorized summary, total, spacer, and original payout totals into one DataFrame
            final_output_df = pd.concat([summary_df, total_row, spacer_row, orig_summary], ignore_index=True)

            # Save the processed data for this payout
            output_csv = os.path.join(output_folder, f"categorized_{payout_file}")
            final_output_df.to_csv(output_csv, index=False)
            print(f"Processed data saved to {output_csv}")

def debug_single_csv(sales_csv, payout_csv):
    sales_df = pd.read_csv(sales_csv)
    sales_df.rename(columns={"Order name": "Order_Number", "Sale ID": "Sales_ID", "Product type": "Category",
                             "Total sales": "Amount"}, inplace=True)

    payout_df = pd.read_csv(payout_csv)
    payout_df.rename(columns={"Order": "Order_Number", "Payout Date": "Payout_Date", "Net": "Net_Amount",
                             "Fee": "Fee_Amount", "Amount": "Gross_Amount",
                             "Transaction Date": "Transaction_Date"}, inplace=True)

    merged_df = payout_df.merge(sales_df, on="Order_Number", how="left")
    merged_df["Category"] = merged_df["Category"].fillna("Uncategorized")

    sales_totals_per_order = sales_df.groupby("Order_Number")["Amount"].sum().reset_index()
    sales_totals_per_order.rename(columns={"Amount": "Sales_Total"}, inplace=True)
    merged_df = merged_df.merge(sales_totals_per_order, on="Order_Number", how="left")

    merged_df["Scaled_Amount"] = (merged_df["Amount"] / merged_df["Sales_Total"]) * merged_df["Gross_Amount"]
    merged_df["Scaled_Amount"] = merged_df["Scaled_Amount"].fillna(merged_df["Gross_Amount"])

    summary_df = merged_df.groupby(["Payout_Date", "Category"]).agg({
        "Scaled_Amount": "sum"
    }).reset_index()
    summary_df.rename(columns={"Scaled_Amount": "Amount"}, inplace=True)
    
    uncategorized_orders = (
        merged_df[merged_df["Category"] == "Uncategorized"]
        .groupby("Payout_Date")["Order_Number"]
        .apply(lambda x: ", ".join(x.dropna().astype(str).unique()))
        .to_dict()
    )

    summary_df["Ref_Number"] = ""
    summary_df["Fee"] = ""
    summary_df["Net"] = ""
    summary_df["Notes"] = ""
    for idx, row in summary_df.iterrows():
        if row["Category"] == "Uncategorized":
            summary_df.at[idx, "Notes"] = uncategorized_orders.get(row["Payout_Date"], "")

    summary_df = summary_df[["Payout_Date", "Category", "Ref_Number", "Amount", "Fee", "Net", "Notes"]]
    
    total_amount = summary_df["Amount"].sum()
    total_row = pd.DataFrame([{"Payout_Date": "TOTAL", "Category": "", "Ref_Number": "", "Amount": total_amount, "Fee": "", "Net": "", "Notes": ""}])
    spacer_row = pd.DataFrame([{"Payout_Date": "", "Category": "", "Ref_Number": "", "Amount": "", "Fee": "", "Net": "", "Notes": ""}])

    ref_col = next((col for col in payout_df.columns if col.lower() in ["reference", "ref", "payout id", "transaction id", "id"]), None)
    if ref_col:
        orig_summary = payout_df.groupby(["Payout_Date", ref_col]).agg({
            "Gross_Amount": "sum",
            "Fee_Amount": "sum",
            "Net_Amount": "sum"
        }).reset_index()
        orig_summary.rename(columns={
            ref_col: "Ref_Number",
            "Gross_Amount": "Amount",
            "Fee_Amount": "Fee",
            "Net_Amount": "Net"
        }, inplace=True)
        orig_summary["Category"] = "Original Payout Total"
    else:
        orig_summary = payout_df.groupby("Payout_Date").agg({
            "Gross_Amount": "sum",
            "Fee_Amount": "sum",
            "Net_Amount": "sum"
        }).reset_index()
        orig_summary.rename(columns={
            "Gross_Amount": "Amount",
            "Fee_Amount": "Fee",
            "Net_Amount": "Net"
        }, inplace=True)
        orig_summary["Ref_Number"] = "N/A"
        orig_summary["Category"] = "Original Payout Total"
        
    orig_summary["Notes"] = ""
    orig_summary = orig_summary[["Payout_Date", "Category", "Ref_Number", "Amount", "Fee", "Net", "Notes"]]
    
    final_output_df = pd.concat([summary_df, total_row, spacer_row, orig_summary], ignore_index=True)

    print("Summary DataFrame preview:")
    print(final_output_df)

def combine_to_google_sheets_ready_excel(input_folder, output_excel_file):
    with pd.ExcelWriter(output_excel_file, engine='openpyxl') as writer:
        for filename in os.listdir(input_folder):
            if filename.startswith("categorized_") and filename.endswith(".csv"):
                file_path = os.path.join(input_folder, filename)
                df = pd.read_csv(file_path)

                sheet_name = os.path.splitext(filename)[0] 
                sheet_name = sheet_name.replace("categorized_", "") 
                sheet_name = re.sub(r'[^A-Za-z0-9]+', '_', sheet_name)
                sheet_name = sheet_name[:31] 

                df.to_excel(writer, sheet_name=sheet_name, index=False)

    print(f"All categorized CSVs combined into '{output_excel_file}' — ready to upload to Google Sheets!")

# Example usage
sales_csv = "sales.csv"
payouts_folder = "payouts_csv/"
output_folder = "categorized_payouts/"
merge_sales_payouts(sales_csv, payouts_folder, output_folder)
combine_to_google_sheets_ready_excel(output_folder, "Sep28combined.xlsx")