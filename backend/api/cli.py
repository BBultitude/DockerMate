"""
CLI preview API: POST /api/cli/preview

Returns the docker command(s) equivalent to an action, without running anything.
The UI calls this before an action (confirm dialog, live create form) and logs the
same commands after it runs. All the command-building lives in backend/cli.py.

Request:  {"op": "container.stop", "params": {"name": "web"}, "mode": "full"}
Response: {"success": true, "op": "...", "mode": "full", "destructive": false,
           "commands": ["docker stop web"]}
"""

import logging
from typing import Any, Dict

from flask import Blueprint, jsonify, request

from backend import cli
from backend.utils.docker_client import get_docker_client

cli_bp = Blueprint('cli', __name__, url_prefix='/api/cli')
logger = logging.getLogger(__name__)

# Ops whose command depends on how the container is configured right now
_FROM_LIVE_CONTAINER = {
    'container.update', 'container.retag', 'container.rollback',
    'container.recreate', 'container.show_run',
}


def _with_live_config(op: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in the container's real config so the command shown is the real one.

    Best effort: if Docker or the container is unavailable, the generator falls
    back to a "[same options as the existing container]" placeholder.
    """
    name = params.get('name')
    if op not in _FROM_LIVE_CONTAINER or not name:
        return params
    try:
        client = get_docker_client()
        attrs = client.containers.get(name).attrs
        image_attrs = None
        try:
            image_attrs = client.images.get(attrs.get('Config', {}).get('Image', '')).attrs
        except Exception:
            pass  # image details only trim default env/labels from the output
        live = cli.params_from_inspect(attrs, image_attrs)
    except Exception as e:
        logger.debug(f"CLI preview: no live config for {name!r}: {e}")
        return params
    if op == 'container.show_run':
        return {**live, **params}
    return {**params, 'image': params.get('image') or live['image'],
            'config': params.get('config') or live}


@cli_bp.route('/preview', methods=['POST'])
def preview():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Request body must be a JSON object'}), 400
    op = data.get('op')
    mode = data.get('mode') or 'full'
    params = data.get('params') or {}
    try:
        if isinstance(params, dict):
            params = _with_live_config(op, params)
        commands = cli.commands(op, params, mode)
    except cli.CliError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    return jsonify({
        'success': True,
        'op': op,
        'mode': mode,
        'destructive': op in cli.DESTRUCTIVE,
        'commands': commands,
    }), 200
