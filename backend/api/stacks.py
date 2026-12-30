"""
Stack API Blueprint

REST API for Docker Compose stacks. A stack is a folder holding a docker-compose.yml;
the stack's name is its id, and every action runs the real `docker compose`
(see backend/services/stack_manager.py).

Endpoints:
- GET    /api/stacks               List stacks (?include_external=true adds compose projects started elsewhere)
- GET    /api/stacks/<name>        Stack details and the state of each container
- GET    /api/stacks/<name>/draft  Draft compose file rebuilt from an external project's containers
- POST   /api/stacks               Create a stack: {"name", "compose_yaml", "description"?, "env_vars"? or "env_text"?}
- PUT    /api/stacks/<name>        Replace the compose file: {"compose_yaml", "description"?, "redeploy"?}
- POST   /api/stacks/<name>/deploy docker compose up -d
- POST   /api/stacks/<name>/start  docker compose start
- POST   /api/stacks/<name>/stop   docker compose stop
- DELETE /api/stacks/<name>        docker compose down [-v] (?remove_volumes=true), then delete the folder
"""

import logging

from flask import Blueprint, jsonify, request

from backend.api.errors import UNEXPECTED_ERROR
from backend.auth.middleware import require_auth
from backend.extensions import limiter
from backend.services.stack_manager import StackManager
from backend.utils.exceptions import StackDeploymentError, StackNotFoundError, ValidationError

logger = logging.getLogger(__name__)

stacks_bp = Blueprint('stacks', __name__, url_prefix='/api/stacks')


def _respond(action, success_status: int = 200):
    """Run action(manager) and turn the result or the error into a JSON response."""
    try:
        with StackManager() as manager:
            return jsonify(action(manager)), success_status
    except StackNotFoundError as e:
        return jsonify({'success': False, 'error': str(e), 'error_type': 'StackNotFoundError'}), 404
    except ValidationError as e:
        return jsonify({'success': False, 'error': str(e), 'error_type': 'ValidationError'}), 400
    except StackDeploymentError as e:
        return jsonify({'success': False, 'error': str(e), 'error_type': 'StackDeploymentError'}), 500
    except Exception as e:
        logger.exception("Unexpected error in stacks API")
        return jsonify({'success': False, 'error': UNEXPECTED_ERROR, 'error_type': 'ServerError'}), 500


def _body() -> dict:
    """The JSON body, or a ValidationError (answered as 400) when it is missing or not an object."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object")
    return data


@stacks_bp.route('', methods=['GET'])
@require_auth()
def list_stacks():
    include_external = request.args.get('include_external', 'false').lower() == 'true'
    return _respond(lambda m: m.list_stacks(include_external=include_external))


@stacks_bp.route('/<stack_id>', methods=['GET'])
@require_auth()
def get_stack(stack_id):
    return _respond(lambda m: m.get_stack(stack_id))


@stacks_bp.route('/<stack_id>/draft', methods=['GET'])
@require_auth()
def draft_stack(stack_id):
    return _respond(lambda m: m.draft_from_project(stack_id))


@stacks_bp.route('', methods=['POST'])
@require_auth()
@limiter.limit("30 per minute", scope="mutation_limit")
def create_stack():
    def create(manager):
        data = _body()
        if 'name' not in data or 'compose_yaml' not in data:
            raise ValidationError('Missing required fields: name, compose_yaml')
        return manager.create_stack(
            name=data['name'],
            compose_yaml=data['compose_yaml'],
            description=data.get('description'),
            env_vars=data.get('env_vars'),
            env_text=data.get('env_text'),
        )
    return _respond(create, 201)


@stacks_bp.route('/<stack_id>', methods=['PUT'])
@require_auth()
@limiter.limit("30 per minute", scope="mutation_limit")
def update_stack(stack_id):
    def update(manager):
        data = _body()
        if 'compose_yaml' not in data:
            raise ValidationError('Missing required field: compose_yaml')
        return manager.update_stack(
            stack_id,
            compose_yaml=data['compose_yaml'],
            description=data.get('description'),
            redeploy=bool(data.get('redeploy', False)),
        )
    return _respond(update)


@stacks_bp.route('/<stack_id>/deploy', methods=['POST'])
@require_auth()
@limiter.limit("10 per minute", scope="mutation_limit")
def deploy_stack(stack_id):
    return _respond(lambda m: m.deploy_stack(stack_id))


@stacks_bp.route('/<stack_id>/start', methods=['POST'])
@require_auth()
@limiter.limit("30 per minute", scope="mutation_limit")
def start_stack(stack_id):
    return _respond(lambda m: m.start_stack(stack_id))


@stacks_bp.route('/<stack_id>/stop', methods=['POST'])
@require_auth()
@limiter.limit("30 per minute", scope="mutation_limit")
def stop_stack(stack_id):
    return _respond(lambda m: m.stop_stack(stack_id))


@stacks_bp.route('/<stack_id>', methods=['DELETE'])
@require_auth()
@limiter.limit("30 per minute", scope="mutation_limit")
def delete_stack(stack_id):
    remove_volumes = request.args.get('remove_volumes', 'false').lower() == 'true'
    return _respond(lambda m: m.delete_stack(stack_id, remove_volumes=remove_volumes))
