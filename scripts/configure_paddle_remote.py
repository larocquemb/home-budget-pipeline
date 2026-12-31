"""Prepare private GPU credentials, verify service, and configure dev/prod clients."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shlex

from postgres_credentials import Cluster, ROOT, read_env
from development_backend import update_env, private_write
from home_budget_pipeline.cli_environment import environment_file
from home_budget_pipeline.receipts.paddle_remote import recognize, validate_url

SERVICE_ENV = ROOT / '.validation/paddle-service/service.env'
KEYS = ('HOME_BUDGET_PADDLE_URL', 'HOME_BUDGET_PADDLE_TOKEN', 'HOME_BUDGET_PADDLE_TIMEOUT')


def client_values(values):
    result = {key: values[key] for key in KEYS}
    validate_url(result['HOME_BUDGET_PADDLE_URL'])
    if len(result['HOME_BUDGET_PADDLE_TOKEN']) < 32:
        raise ValueError('Service token must have at least 32 characters')
    result['HOME_BUDGET_PADDLE_OCR'] = 'true'
    return result


def verify(path):
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('RGB', (900, 350), 'white')
    ImageDraw.Draw(image).text((30, 30), 'BROWNROOK OCR CHECK\nTOTAL 12.34',
                              fill='black', font=ImageFont.load_default(size=40))
    with environment_file(path):
        result = recognize(image, dpi=200)
    if not all(word in result.text for word in ('BROWNROOK', '12.34')):
        raise ValueError('Remote synthetic recognition failed')
    print(json.dumps({'status': 'success', 'runtime': result.runtime}))


def configure_prod(values, client):
    cluster = Cluster(values)
    # Refuse activation before the new application manifests have been deployed.
    clients = []
    for item in cluster.get('deployments')['items']:
        if any(ref.get('secretRef', {}).get('name') == 'paddle-remote'
               for c in item['spec']['template']['spec'].get('containers', [])
               for ref in c.get('envFrom', [])):
            clients.append(item['metadata']['name'])
    if not clients:
        raise ValueError('Deploy the GPU client application/manifests before activation')
    cluster.prepare_restarts(clients)
    desired = {'apiVersion': 'v1', 'kind': 'Secret', 'type': 'Opaque',
               'metadata': {'name': 'paddle-remote', 'namespace': values['KUBE_NAMESPACE']},
               'stringData': client}
    cluster.run('apply', '-f', '-', payload=json.dumps(desired))
    for name in clients:
        cluster.restart_deployment(name)
    print('Configured production Paddle clients and requested worker restarts.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'check', 'dev', 'prod'))
    parser.add_argument('--service-env', type=Path, default=SERVICE_ENV)
    parser.add_argument('--url', default='http://192.168.2.201:11436')
    args = parser.parse_args()
    if args.action == 'prepare':
        values = {'HOME_BUDGET_PADDLE_URL': validate_url(args.url),
                  'HOME_BUDGET_PADDLE_TOKEN': secrets.token_hex(32),
                  'HOME_BUDGET_PADDLE_TIMEOUT': '120'}
        private_write(args.service_env, ''.join(k+'='+shlex.quote(v)+'\n' for k,v in values.items()), exclusive=True)
        print('Prepared private service env; existing files are never overwritten.')
        return
    values = client_values(read_env(args.service_env))
    verify(args.service_env)
    if args.action == 'dev':
        path = ROOT / '.env.dev'
        original = path.read_text()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        private_write(SERVICE_ENV.parent / ('env.dev.before-gpu.'+stamp), original, exclusive=True)
        private_write(path, update_env(original, values))
        os.chmod(path, 0o600)
        print('Updated .env.dev; restart the native development receipt worker.')
    elif args.action == 'prod':
        configure_prod(read_env(ROOT / '.env.k3s'), values)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Underlying HTTP/Kubernetes exceptions can include credential-bearing inputs.
        raise SystemExit('Paddle configuration failed; verify service readiness, private env and deployment state.') from None
