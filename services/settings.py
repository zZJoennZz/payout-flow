import importlib.util
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock
from services.batches import get_profiles
from services.quickbooks import BASE_DIR, LOCK_PATH, get_qbo_settings

CONFIG = BASE_DIR / 'config'
MAPPINGS = {'standard': 'account_mapping.json', 'dragonfly': 'account_mapping_customer.json'}


def mapping_path(profile):
    if profile not in MAPPINGS or get_profiles()[profile]['mapping'] != MAPPINGS[profile]:
        raise ValueError('Invalid profile mapping configuration.')
    return CONFIG / MAPPINGS[profile]


def load_mapping(profile):
    return json.loads(mapping_path(profile).read_text(encoding='utf-8'))


def connection(profile):
    settings = get_qbo_settings(profile)
    if not settings['realm_id'].isdigit():
        raise ValueError('Configure a valid QuickBooks company ID in .env.')
    env = os.environ.copy()
    env['QBO_ENVIRONMENT'] = settings['environment']
    token = Path(env.get('QBO_TOKEN_FILE', '.qbo_tokens.json'))
    token = (BASE_DIR / token).resolve()
    env['QBO_TOKEN_FILE'] = str(token)
    if token.is_file():
        env.pop('QBO_REFRESH_TOKEN', None)
        env.pop('QBO_ACCESS_TOKEN', None)
    spec = importlib.util.spec_from_file_location('qbo_settings_client', BASE_DIR / 'scripts' / '03QB.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with FileLock(str(LOCK_PATH), timeout=0):
        qbo = module.QuickBooks(env, False)
        qbo.refresh()
        company = qbo.request('GET', 'companyinfo/' + settings['realm_id']).get('CompanyInfo', {})
        accounts = qbo.query_all('Account')
        entities = qbo.query_all(settings['entity_type'])
    active = [{'name': a.get('FullyQualifiedName', a.get('Name')), 'type': a.get('AccountType')} for a in accounts if a.get('Active', True)]
    entity = next((e.get('DisplayName') for e in entities if str(e.get('Id')) == settings['entity_id'] and e.get('Active', True)), None)
    return {'company': company.get('CompanyName', settings['realm_id']), 'accounts': sorted(active, key=lambda a: a['name'] or ''), 'entity': entity}


def validate_mapping(profile, mapping, accounts):
    def check(name, bank=False):
        return sum(a['name'] == name and (not bank or a['type'] == 'Bank') for a in accounts) == 1
    issues = []
    if not check(mapping['bank_account'], True):
        issues.append('Bank account must match one active Bank account.')
    if profile == 'standard' and not check(mapping['fee_account']):
        issues.append('Fee account must match one active account.')
    for category, name in mapping['category_accounts'].items():
        if not name.startswith('REVIEW_') and not check(name):
            issues.append(f'{category}: account not found uniquely.')
    return issues


def save_mapping(profile, form, expected):
    path = mapping_path(profile)
    with FileLock(str(CONFIG / '.mapping.lock'), timeout=0):
        old = path.read_text(encoding='utf-8')
        import hashlib
        if hashlib.sha256(old.encode()).hexdigest() != expected:
            raise ValueError('Mapping changed. Reload the page and try again.')
        mapping = json.loads(old)
        mapping['bank_account'] = form.get('bank_account', '').strip()
        if profile == 'standard':
            mapping['fee_account'] = form.get('fee_account', '').strip()
        categories = form.getlist('category')
        targets = form.getlist('target')
        if len(categories) != len(targets) or not categories or len(categories) > 500:
            raise ValueError('Invalid category rows.')
        rows = {}
        for category, target in zip(categories, targets):
            category, target = category.strip(), target.strip()
            if not category or not target or category in rows:
                raise ValueError('Category and account are required; categories must be unique.')
            rows[category] = target
        mapping['category_accounts'] = rows
        if not mapping['bank_account'] or (profile == 'standard' and not mapping['fee_account']):
            raise ValueError('Required accounts are missing.')
        live = connection(profile)
        issues = validate_mapping(profile, mapping, live['accounts'])
        if issues:
            raise ValueError(' '.join(issues))
        backup = BASE_DIR / 'storage' / 'mapping_backups'
        backup.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        (backup / f'{path.stem}-{stamp}.json').write_text(old, encoding='utf-8')
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=CONFIG, delete=False) as f:
                tmp = Path(f.name)
                json.dump(mapping, f, indent=2, ensure_ascii=False)
                f.write('\n')
            tmp.replace(path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
