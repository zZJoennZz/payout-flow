#!/usr/bin/env python3

"""Upload categorized Shopify payouts as QuickBooks Online bank deposits.

Default: dry run. Live posting: --post (review accounting implications first).

Requires: pip install requests python-dotenv

"""

import argparse

import csv

import hashlib

import json

import os

import shutil

import sys

from collections import defaultdict

from datetime import datetime

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from pathlib import Path

import requests

CENT = Decimal('0.01')

REQUIRED = {'Payout_Date', 'Category', 'Ref_Number', 'Amount', 'Fee', 'Net', 'Notes'}

def money(value):

    raw = str(value or '').strip().replace(',', '').replace('$', '')

    if raw.startswith('(') and raw.endswith(')'):

        raw = '-' + raw[1:-1]

    try:

        result = Decimal(raw).quantize(CENT, rounding=ROUND_HALF_UP)

    except InvalidOperation as exc:

        raise ValueError(f'Invalid amount: {value!r}') from exc

    if not result.is_finite():

        raise ValueError('Non-finite monetary value')

    return result

def read_payout(path):

    with path.open(newline='', encoding='utf-8-sig') as stream:

        reader = csv.DictReader(stream)

        if not reader.fieldnames or not REQUIRED.issubset(set(reader.fieldnames)):

            raise ValueError(f'Missing required columns: {sorted(REQUIRED - set(reader.fieldnames or []))}')

        rows = list(reader)

    categories = []

    totals = []

    issues = []

    for row in rows:

        category = (row['Category'] or '').strip()

        date = (row['Payout_Date'] or '').strip()

        if date == 'TOTAL' or (not date and not category):

            continue

        if category == 'Original Payout Total':

            totals.append(row)

        else:

            categories.append(row)

    if len(totals) != 1:

        issues.append(f'Expected exactly one Original Payout Total row, found {len(totals)}; split multi-payout files')

    if not categories:

        issues.append('No category rows')

    if issues:

        return None, issues

    total = totals[0]

    date = (total['Payout_Date'] or '').strip()

    ref = (total['Ref_Number'] or '').strip()

    try:

        datetime.strptime(date, '%Y-%m-%d')

    except ValueError:

        issues.append('Invalid payout date')

    if not ref or ref.upper() == 'N/A':

        issues.append('Missing unique payout reference')

    try:

        gross, fee, net = (money(total[k]) for k in ('Amount', 'Fee', 'Net'))

    except ValueError as exc:

        return None, [str(exc)]

    if gross - fee != net:

        issues.append(f'Original payout not balanced: {gross} - {fee} != {net}')

    if fee < 0:

        issues.append('Fee is negative; expected positive fee in original payout summary')

    mapped = defaultdict(lambda: Decimal('0.00'))

    for row in categories:

        cat = (row['Category'] or '').strip()

        if cat.casefold() in ('uncategorized', 'unknown', ''):

            issues.append(f'Uncategorized row (orders: {row.get("Notes", "")})')

        if (row['Payout_Date'] or '').strip() != date:

            issues.append(f'Category row date differs from payout date: {cat}')

        try:

            mapped[cat] += money(row['Amount'])

        except ValueError as exc:

            issues.append(f'{cat}: {exc}')

    if sum(mapped.values(), Decimal('0.00')) != gross:

        issues.append(f'Category gross {sum(mapped.values(), Decimal("0.00"))} != payout gross {gross}')

    return {'date': date, 'ref': ref, 'gross': gross, 'fee': fee, 'net': net, 'categories': dict(mapped)}, issues

class QuickBooks:

    def __init__(self, env, dry_run):

        self.env = env

        self.dry_run = dry_run

        self.realm = env.get('QBO_REALM_ID', '')

        self.base = ('https://sandbox-quickbooks.api.intuit.com' if env.get('QBO_ENVIRONMENT', 'sandbox') == 'sandbox'

                     else 'https://quickbooks.api.intuit.com')

        self.token_path = Path(env.get('QBO_TOKEN_FILE', '.qbo_tokens.json'))

        self.access_token = env.get('QBO_ACCESS_TOKEN', '').strip()

        self.refresh_token = env.get('QBO_REFRESH_TOKEN', '').strip()

        # An explicitly supplied .env token takes priority. This allows recovery

        # after reauthorization even when the saved token file is stale.

        if self.token_path.exists() and not self.refresh_token:

            saved = json.loads(self.token_path.read_text(encoding='utf-8'))

            self.refresh_token = saved.get('refresh_token', '')

            self.access_token = saved.get('access_token', self.access_token)

    def refresh(self):

        client = self.env.get('QBO_CLIENT_ID', '').strip()

        secret = self.env.get('QBO_CLIENT_SECRET', '').strip()

        if not all((client, secret, self.refresh_token, self.realm)):

            raise RuntimeError('Missing QuickBooks client credentials, realm ID, or refresh token')

        response = requests.post(

            'https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer',

            auth=(client, secret),

            data={'grant_type': 'refresh_token', 'refresh_token': self.refresh_token},

            timeout=30,

        )

        if not response.ok:

            try:

                error = response.json()

            except ValueError:

                error = {}

            code = error.get('error', 'unknown')

            description = error.get('error_description', f'HTTP {response.status_code}')

            hint = (

                ' Reauthorize your QuickBooks company and replace QBO_REFRESH_TOKEN '

                'in .env with the newly issued token. Confirm sandbox/production '

                'credentials match. The script cannot repair a revoked token.'

                if code == 'invalid_grant' else ''

            )

            raise RuntimeError(

                f'QuickBooks OAuth failed ({response.status_code}): '

                f'{code}: {description}.{hint}'

            )

        data = response.json()

        new_access = data['access_token']

        new_refresh = data['refresh_token']

        # Write rotated credentials atomically before using them.

        self.token_path.parent.mkdir(parents=True, exist_ok=True)

        tmp = self.token_path.with_name(self.token_path.name + '.tmp')

        try:

            with tmp.open('w', encoding='utf-8') as stream:

                json.dump({'access_token': new_access, 'refresh_token': new_refresh}, stream)

            try:

                tmp.chmod(0o600)

            except OSError:

                pass

            tmp.replace(self.token_path)

        finally:

            tmp.unlink(missing_ok=True)

        self.access_token = new_access

        self.refresh_token = new_refresh

        # Prevent an old .env token from overriding the saved rotated token

        # on the next run: update .env or remove QBO_REFRESH_TOKEN from it.

        print(f'Tokens refreshed and saved to {self.token_path}. '

              'Remove QBO_REFRESH_TOKEN and QBO_ACCESS_TOKEN from .env '

              'after confirming the token file works.')

    def request(self, method, endpoint, **kwargs):

        if not self.access_token:

            self.refresh()

        url = f'{self.base}/v3/company/{self.realm}/{endpoint}'

        headers = {'Authorization': f'Bearer {self.access_token}', 'Accept': 'application/json', 'Content-Type': 'application/json'}

        response = requests.request(method, url, headers=headers, timeout=45, **kwargs)

        if response.status_code == 401:

            self.refresh()

            headers['Authorization'] = f'Bearer {self.access_token}'

            response = requests.request(method, url, headers=headers, timeout=45, **kwargs)

        if not response.ok:

            try:

                error_details = json.dumps(response.json(), indent=2)

            except ValueError:

                error_details = response.text



            raise RuntimeError(

                f"QuickBooks API error ({response.status_code})n"

                f"Endpoint: {endpoint}n"

                f"Details:n{error_details}"

            )



        return response.json()

    def query_all(self, entity):

        results = []

        start = 1

        while True:

            sql = f'SELECT * FROM {entity} STARTPOSITION {start} MAXRESULTS 1000'

            data = self.request('GET', 'query', params={'query': sql, 'minorversion': 75})

            batch = data.get('QueryResponse', {}).get(entity, [])

            results.extend(batch)

            if len(batch) < 1000:

                return results

            start += 1000

def setup_accounts(qbo, config, create=False):

    """Preview or explicitly create missing mapped accounts, including parents."""

    accounts = qbo.query_all('Account')

    targets = set(config['category_accounts'].values()) | {config['fee_account']}

    targets = sorted(t for t in targets if isinstance(t, str) and not t.startswith('REVIEW_'))

    planned = []

    for full_name in targets:

        if any(a.get('FullyQualifiedName', a.get('Name')) == full_name and a.get('Active', True) for a in accounts):

            continue

        parts = full_name.split(':')

        for i in range(1, len(parts) + 1):

            full = ':'.join(parts[:i])

            if not any(a.get('FullyQualifiedName', a.get('Name')) == full for a in accounts) and full not in planned:

                planned.append(full)

    if not planned:

        print('All mapped accounts already exist.')

        return

    print('Missing account hierarchy:')

    for full in planned:

        print('  ' + full)

    if not create:

        print('Preview only. Use --create-accounts to create these accounts after reviewing.')

        return

    if qbo.env.get('QBO_ENVIRONMENT', 'sandbox') != 'sandbox':

        raise RuntimeError('Account creation is restricted to sandbox. Review mappings before changing production books.')

    if input('Type CREATE to confirm account creation in sandbox: ').strip() != 'CREATE':

        print('Cancelled.')

        return

    for full in planned:

        parts = full.split(':')

        name = parts[-1]

        parent_name = ':'.join(parts[:-1])

        # Fee account and its parents are expenses; all sales hierarchy is income.

        is_fee = full == config['fee_account'] or config['fee_account'].startswith(full + ':')

        account_type = 'Expense' if is_fee else 'Income'

        payload = {'Name': name, 'AccountType': account_type,

                   'AccountSubType': 'BankCharges' if is_fee else 'SalesOfProductIncome'}

        if parent_name:

            parent = next((a for a in accounts if a.get('FullyQualifiedName', a.get('Name')) == parent_name and a.get('Active', True)), None)

            if parent is None:

                raise ValueError(f'Missing or inactive parent: {parent_name}')

            payload.update(SubAccount=True, ParentRef={'value': parent['Id']})

        result = qbo.request('POST', 'account', json=payload)

        account = result['Account']

        accounts.append(account)

        print(f'CREATED {full}: ID {account["Id"]}')





def account_id(accounts, full_name, expected_type=None):

    matches = [a for a in accounts if a.get('FullyQualifiedName', a.get('Name')) == full_name and a.get('Active', True)]

    if expected_type:

        matches = [a for a in matches if a.get('AccountType') == expected_type]

    if len(matches) != 1:

        raise ValueError(f'Account {full_name!r} not found uniquely (matches: {len(matches)})')

    return matches[0]['Id']

def build_deposit(payout, config, accounts, vendor_id):

    lines = []

    for cat, amount in sorted(payout['categories'].items()):

        target = config['category_accounts'].get(cat)

        if not target or str(target).startswith('REVIEW_'):

            raise ValueError(f'No approved account mapping for {cat!r}')

        if amount == 0:

            continue

        lines.append({'Amount': float(amount), 'DetailType': 'DepositLineDetail',

                      'Description': cat,

                      'DepositLineDetail': {'AccountRef': {'value': account_id(accounts, target)},
                                            'Entity': {'value': str(vendor_id), 'type': 'Vendor'}}})

    if payout['fee']:

        lines.append({'Amount': float(-payout['fee']), 'DetailType': 'DepositLineDetail',

                      'Description': 'Processing Fees',

                      'DepositLineDetail': {'AccountRef': {'value': account_id(accounts, config['fee_account'])},
                                            'Entity': {'value': str(vendor_id), 'type': 'Vendor'}}})

    if sum((Decimal(str(x['Amount'])) for x in lines), Decimal('0.00')) != payout['net']:

        raise ValueError('Prepared deposit lines do not reconcile')

    marker = f'SHOPIFY-PAYOUT:{payout["ref"]}'

    return {'DepositToAccountRef': {'value': account_id(accounts, config['bank_account'], 'Bank')},

            'TxnDate': payout['date'], 'PrivateNote': marker, 'Line': lines}


def write_review(path, review_dir, reasons):
    review_dir.mkdir(parents=True, exist_ok=True)

    target = review_dir / path.name

    # Move the problematic CSV out of categorized_payouts.
    if path.resolve() != target.resolve():
        if target.exists():
            raise FileExistsError(
                f"Review file already exists: {target}. "
                "Resolve it before moving another file."
            )

        shutil.move(str(path), str(target))

    # Save the issues alongside the CSV.
    issues_path = review_dir / f"{path.stem}_issues.csv"

    with issues_path.open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.writer(stream)
        writer.writerow(["File", "Issue"])

        for reason in reasons:
            writer.writerow([path.name, reason])

    print(
        f"REVIEW: {path.name} moved to {review_dir} "
        f"because: {'; '.join(reasons)}"
    )

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument('--input', default='./categorized_payouts')

    parser.add_argument('--review', default='./manual_review')

    parser.add_argument('--config', default='./account_mapping.json')

    parser.add_argument('--post', action='store_true', help='Create real QuickBooks deposits (default is preview)')

    parser.add_argument('--limit', type=int, default=None, help='Maximum number of deposits to attempt')

    parser.add_argument('--setup-accounts', action='store_true', help='Preview missing mapped accounts without posting deposits')

    parser.add_argument('--create-accounts', action='store_true', help='Create missing mapped accounts in sandbox only, with confirmation')

    args = parser.parse_args()

    try:

        from dotenv import load_dotenv

        load_dotenv()

    except ImportError:

        pass

    config = json.loads(Path(args.config).read_text(encoding='utf-8'))

    if args.setup_accounts or args.create_accounts:

        qbo = QuickBooks(os.environ, True)

        setup_accounts(qbo, config, create=args.create_accounts)

        return 0

    input_dir, review_dir = Path(args.input), Path(args.review)

    files = sorted(input_dir.glob('categorized_*.csv'))

    if not files:

        print(f'No categorized CSVs in {input_dir}')

        return 1

    valid = []

    seen = set()

    for path in files:

        try:

            payout, issues = read_payout(path)

            if payout:

                missing = [cat for cat in payout['categories'] if not config['category_accounts'].get(cat) or

                           str(config['category_accounts'].get(cat)).startswith('REVIEW_')]

                issues += [f'Unmapped category: {cat}' for cat in missing]

                if payout['ref'] in seen:

                    issues.append('Duplicate payout reference within input folder')

                seen.add(payout['ref'])

            if issues:

                write_review(path, review_dir, issues)

            else:

                valid.append((path, payout))

        except Exception as exc:

            write_review(path, review_dir, [f'Parse error: {exc}'])

    print(f'Validated: {len(valid)} ready; {len(files)-len(valid)} for manual review')

    if not args.post:

        for path, p in valid:

            print(f'PREVIEW {path.name}: {p["date"]}, ref={p["ref"]}, gross={p["gross"]}, fee=-{p["fee"]}, net={p["net"]}, categories={p["categories"]}')

        print('No QuickBooks entries created. Use --post only after confirming accounting treatment.')

        return 0

    if not valid:

        return 0

    
    environment = os.environ.get("QBO_ENVIRONMENT", "sandbox").strip().lower()

    if environment not in ("sandbox", "production"):
        raise RuntimeError(f"Invalid QBO_ENVIRONMENT: {environment}")

    if environment == "production":
        print("\nWARNING: You are posting to REAL QuickBooks!")
        confirmation = input("Type POST PRODUCTION to continue: ")

        if confirmation.strip() != "POST PRODUCTION":
            raise RuntimeError("Production posting cancelled.")


    qbo = QuickBooks(os.environ, False)

    accounts = qbo.query_all('Account')

    vendors = qbo.query_all('Vendor')

    print("\nAvailable Shopify-related vendors:")

    for vendor in vendors:

        name = vendor.get("DisplayName", "")

        if "shop" in name.lower():

            print(

                f"ID: {vendor['Id']} | "

                f"Name: {name} | "

                f"Active: {vendor.get('Active', True)}"

            )

    # matches = [v for v in vendors if v.get('DisplayName', '').casefold() == 'shopify' and v.get('Active', True)]

    # if len(matches) != 1:

    #     print(f'ERROR: Expected exactly one active Shopify vendor; found {len(matches)}', file=sys.stderr)

    #     return 2

    # vendor_id = matches[0]['Id']

    # raise RuntimeError('Vendor ID 36 is not Shopify. Configure the correct Shopify entity before live posting.')

    vendor_id = os.environ.get('QBO_DEPOSIT_VENDOR_ID', '0').strip()
    vendor = next((v for v in vendors if str(v.get('Id')) == vendor_id and v.get('Active', True)), None)
    if vendor is None:
        raise RuntimeError(f'Active QuickBooks vendor ID {vendor_id} not found')
    print(f"SANDBOX TEST VENDOR: {vendor['DisplayName']} (ID: {vendor_id})")
    if vendor['DisplayName'].casefold() != 'shopify':
        print('WARNING: Received From will show this vendor, NOT Shopify.')

    # Query all existing deposits, checking the persistent payout marker before creating new ones.

    existing = qbo.query_all('Deposit')

    existing_markers = {d.get('PrivateNote', '') for d in existing}

    attempted = 0
    for path, payout in valid:

        marker = f'SHOPIFY-PAYOUT:{payout["ref"]}'

        if marker in existing_markers:

            print(f'SKIP existing deposit: {path.name} ({marker})')

            continue

        try:

            payload = build_deposit(payout, config, accounts, vendor_id)

        except Exception as exc:

            write_review(path, review_dir, [f'QuickBooks mapping error: {exc}'])

            continue

        # API errors are not retried for POST: verify QBO first to avoid duplicates on timeouts.
        if args.limit is not None and attempted >= args.limit:
            break
        attempted += 1

        try:

            print(json.dumps(payload, indent=2))

            result = qbo.request('POST', 'deposit', json=payload)

        except Exception as exc:

            write_review(path, review_dir, [f'Posting outcome uncertain; check QBO before retry: {exc}'])

            continue

        deposit_id = result.get('Deposit', {}).get('Id', '')

        print(f'POSTED {path.name}: QuickBooks Deposit ID {deposit_id}')

        existing_markers.add(marker)

    return 0

if __name__ == '__main__':

    sys.exit(main())
