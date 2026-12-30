"""
DockerMate - Container Manager Service (Sprint 2 Task 4 + Task 7 Fixes)
=========================================================================

High-level service layer for container lifecycle management with:
- CRUD operations (create, read, update, delete)
- Lifecycle controls (start, stop, restart)
- Hardware-aware validation and limits enforcement
- Non-blocking health validation (async polling)
- Database state synchronization with full metadata extraction
- Comprehensive error handling

TASK 7 FIXES:
- Issue 3: Fixed _sync_database_state() to extract ports/volumes/env_vars
- Issue 4: Added get_container_health() for async health polling
- Removed blocking health validation from create_container()

Usage:
    from backend.services.container_manager import ContainerManager
    
    manager = ContainerManager()
    
    # Create container (returns immediately)
    container = manager.create_container(
        name='my-nginx',
        image='nginx:latest',
        environment='prod',
        auto_start=True,
        pull_if_missing=True
    )
    
    # Poll health status (non-blocking)
    health = manager.get_container_health('my-nginx')
    
    # Lifecycle operations
    manager.start_container('my-nginx')
    manager.stop_container('my-nginx')
    manager.restart_container('my-nginx')
    manager.delete_container('my-nginx', force=False)
    
    # Query operations
    containers = manager.list_containers(environment='prod', state='running')
    container = manager.get_container('my-nginx')
    
    # Update operations (Phase 1: labels only)
    manager.update_container('my-nginx', labels={'version': '1.2.0'})

Educational Notes:
- Service layer pattern separates business logic from API routes
- Hardware limits enforced from the live hardware profile (utils/hardware_detector.get_hardware)
- Docker SDK integration via DockerClient from Task 2
- Database persistence via Container model from Task 3
- Non-blocking health checks teach async monitoring patterns
- Error handling with custom exceptions for clear API responses
"""

import copy
import logging
import json
import re
from typing import List, Dict, Optional, Any
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy.orm import Session
from docker.errors import NotFound, APIError, ImageNotFound
from docker.utils import convert_port_bindings, convert_volume_binds

from backend.utils.docker_client import get_docker_client, docker_operation
from backend.utils.exceptions import (
    ContainerNotFoundError,
    ContainerOperationError,
    DockerConnectionError,
    ValidationError
)
from backend.models.database import SessionLocal, utcnow
from backend.utils.hardware_detector import get_hardware
from backend.utils.image_ref import split_image_ref
from backend.services import annotations

# Configure logging
logger = logging.getLogger(__name__)

# Environment tag: one fixed set, stored lowercase. 'prod' means protected: destructive
# actions on it need its name repeated (see ContainerManager.require_confirm).
ENVIRONMENTS = ('dev', 'test', 'prod')
PROTECTED_ENVIRONMENT = 'prod'
_LEGACY_ENVIRONMENTS = {'stg': 'test', 'staging': 'test', 'uat': 'test'}


def normalize_environment(value: Optional[str], strict: bool = True) -> Optional[str]:
    """dev/test/prod (case-insensitive; old stg/staging/uat mean test). Empty -> None."""
    if value is None or not str(value).strip():
        return None
    cleaned = str(value).strip().lower()
    cleaned = _LEGACY_ENVIRONMENTS.get(cleaned, cleaned)
    if cleaned in ENVIRONMENTS:
        return cleaned
    if strict:
        raise ValidationError(f"Invalid environment '{value}'. Must be one of: {', '.join(ENVIRONMENTS)}")
    return None


class ContainerManager:
    """
    Service class for container lifecycle management.
    
    Provides high-level operations for container CRUD, lifecycle control,
    and validation. Enforces hardware limits and maintains database state.
    
    Design Principles:
    - Hardware-aware: Enforces limits based on detected profile
    - Database-backed: Syncs container state to SQLite
    - Fail-fast: Validates before Docker operations
    - Educational: Shows CLI equivalents for learning
    
    Phase 1 Implementation (Task 4):
    - Full CRUD operations
    - Lifecycle controls (start/stop/restart)
    - Labels-only updates (non-destructive)
    - Non-blocking health validation
    
    Phase 2 (Task 6):
    - Full update via recreate workflow
    - Port conflict detection
    - Advanced volume validation
    """
    
    def __init__(self, db: Optional[Session] = None):
        """
        Initialize ContainerManager.
        
        Args:
            db: Database session (optional, creates new if not provided)
        
        Educational:
            - Dependency injection allows testing with mock database
            - Default session creation for convenience in production
        """
        self.db = db or SessionLocal()
        self._owns_session = db is None
    
    def __enter__(self):
        """Context manager entry."""
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - cleanup database session if we own it."""
        if self._owns_session and self.db:
            self.db.close()
    
    def _get_host_config(self):
        """The detected hardware profile (live, cached): cpu_cores, ram_gb, profile_name, ..."""
        return get_hardware()

    def _extract_port_list(self, network_settings: dict) -> list:
        """Extract Docker port bindings into a deduplicated list of dicts."""
        ports_list = []
        seen_ports: set = set()
        for container_port, host_bindings in network_settings.get('Ports', {}).items():
            if not host_bindings:
                continue
            port_parts = container_port.split('/')
            port_num = port_parts[0]
            protocol = port_parts[1] if len(port_parts) > 1 else 'tcp'
            for binding in host_bindings:
                host_port = binding.get('HostPort', '')
                port_key = f"{port_num}/{protocol}:{host_port}"
                if port_key not in seen_ports:
                    seen_ports.add(port_key)
                    ports_list.append({
                        'container': port_num,
                        'host': host_port,
                        'protocol': protocol,
                        'host_ip': binding.get('HostIp', '0.0.0.0'),
                    })
        return ports_list

    def _parse_docker_timestamp(self, ts_str: str) -> Optional[datetime]:
        """Parse a Docker timestamp string, returning None on failure."""
        if not ts_str:
            return None
        try:
            return datetime.fromisoformat(ts_str.rstrip('Z'))
        except Exception:
            return None

    def _read_docker_recreate_config(self, attrs: dict) -> dict:
        """Extract the config fields needed to recreate a container from Docker attrs."""
        config = attrs.get('Config', {})
        host = attrs.get('HostConfig', {})
        network_settings = attrs.get('NetworkSettings', {})
        # HostConfig.PortBindings is set even when the container is stopped;
        # NetworkSettings.Ports is empty then.
        network_ports = host.get('PortBindings') or {}
        return {
            'env_vars': config.get('Env') or [],
            'labels': config.get('Labels') or {},
            'restart_name': host.get('RestartPolicy', {}).get('Name', 'no'),
            'nano_cpus': host.get('NanoCpus', 0),
            'memory': host.get('Memory', 0),
            'port_bindings': {k: v for k, v in network_ports.items() if v},
            'binds': host.get('Binds') or [],
            'networks': list(network_settings.get('Networks', {}).keys()),
            # Only a fixed IP chosen by the user shows up as IPAMConfig; automatic ones do not
            'ips': {name: (info.get('IPAMConfig') or {}).get('IPv4Address')
                    for name, info in network_settings.get('Networks', {}).items()
                    if (info.get('IPAMConfig') or {}).get('IPv4Address')},
        }

    def _build_recreate_body(self, client, old_docker, image: str, cfg: dict, first_net: Optional[str]) -> dict:
        """
        The body for Docker's create call: the old container's own Config and HostConfig
        (command, entrypoint, user, capabilities, devices, tmpfs, log config, ...) with the
        fields in ``cfg`` and the new ``image`` put on top. Copying the whole thing means
        a recreate cannot silently drop a setting DockerMate does not know about.
        """
        attrs = old_docker.attrs
        config = copy.deepcopy(attrs.get('Config') or {})
        host = copy.deepcopy(attrs.get('HostConfig') or {})

        # Values the old image supplied (PATH, default command...) must not be pinned onto the
        # new image, so anything identical to the old image's own config is left out.
        try:
            image_config = client.images.get(attrs.get('Image')).attrs.get('Config') or {}
        except Exception:
            image_config = {}
        for key in ('Cmd', 'Entrypoint', 'WorkingDir', 'User', 'StopSignal', 'Healthcheck'):
            if config.get(key) == image_config.get(key):
                config.pop(key, None)
        baked_env = set(image_config.get('Env') or [])

        config['Image'] = image
        config['Env'] = [e for e in cfg['env_vars'] if e not in baked_env]
        config['Labels'] = cfg['labels']
        config.pop('Volumes', None)  # the Binds below say which paths are mounted
        if config.get('Hostname') == old_docker.id[:12]:
            config.pop('Hostname')  # Docker's default (the old container id) is not a setting

        host['PortBindings'] = convert_port_bindings(cfg.get('port_bindings') or {})
        config['ExposedPorts'] = {**(config.get('ExposedPorts') or {}), **{p: {} for p in host['PortBindings']}}

        binds = list(convert_volume_binds(cfg.get('binds') or []))
        taken = {b.split(':')[1] for b in binds if ':' in b} | {m.get('Target') for m in host.get('Mounts') or []}
        for mount in attrs.get('Mounts') or []:  # anonymous volumes (64-hex names) keep their data
            if (mount.get('Type') == 'volume' and re.fullmatch(r'[0-9a-f]{64}', mount.get('Name') or '')
                    and mount.get('Destination') not in taken):
                binds.append(f"{mount['Name']}:{mount['Destination']}")
        host['Binds'] = binds or None

        policy = dict(host.get('RestartPolicy') or {})
        if policy.get('Name', '') != (cfg.get('restart_name') or ''):
            policy = {'Name': cfg.get('restart_name') or 'no', 'MaximumRetryCount': 0}
        host['RestartPolicy'] = policy
        host['NanoCpus'] = cfg.get('nano_cpus', 0)
        if cfg.get('memory', 0) != host.get('Memory', 0):
            host['MemorySwap'] = 0  # an old swap limit below the new memory limit would be refused
        host['Memory'] = cfg.get('memory', 0)
        if first_net:
            host['NetworkMode'] = first_net

        return {**config, 'HostConfig': host}

    def _apply_recreate_overrides(self, cfg: dict, ports, volumes, environment,
                                   networks, restart_policy, cpu_limit, memory_limit, labels) -> list:
        """Apply optional override parameters to a recreate config dict. Returns list of changed fields."""
        changes = []
        if ports is not None:
            cfg['port_bindings'] = ports
            changes.append('ports')
        if volumes is not None:
            cfg['binds'] = volumes
            changes.append('volumes')
        if environment is not None:
            cfg['env_vars'] = [f"{k}={v}" for k, v in environment.items()]
            changes.append('environment')
        if networks is not None:
            cfg['networks'] = networks
            changes.append('networks')
        if restart_policy is not None:
            valid_policies = ['no', 'always', 'unless-stopped', 'on-failure']
            if restart_policy not in valid_policies:
                raise ValidationError(f"Invalid restart policy. Must be one of: {', '.join(valid_policies)}")
            cfg['restart_name'] = restart_policy
            changes.append('restart_policy')
        if cpu_limit is not None:
            if cpu_limit <= 0:
                raise ValidationError("CPU limit must be greater than 0")
            cfg['nano_cpus'] = int(cpu_limit * 1_000_000_000)
            changes.append('cpu_limit')
        if memory_limit is not None:
            if memory_limit <= 0:
                raise ValidationError("Memory limit must be positive")
            cfg['memory'] = memory_limit  # bytes, same unit as create_container
            changes.append('memory_limit')
        self._check_hardware_limits(cpu_limit, memory_limit)  # against this host's cores/RAM
        if labels is not None:
            cfg['labels'].update(labels)
            changes.append('labels')
        return changes

    def _ensure_image_available(self, client, image: str, pull_if_missing: bool) -> None:
        try:
            client.images.get(image)
            logger.debug(f"Image found locally: {image}")
        except ImageNotFound:
            if pull_if_missing:
                logger.info(f"Pulling image: {image}")
                try:
                    client.images.pull(image)
                    logger.info(f"Successfully pulled image: {image}")
                except Exception as e:
                    raise ContainerOperationError(f"Failed to pull image {image}: {e}")
            else:
                raise ValidationError(
                    f"Image '{image}' not found locally. Set pull_if_missing=True to auto-pull."
                )

    def _check_name_unique(self, client, name: str) -> None:
        try:
            existing = client.containers.get(name)
            raise ValidationError(
                f"Container with name '{name}' already exists (ID: {existing.short_id})"
            )
        except NotFound:
            pass

    def _build_container_config(
        self, name: str, image: str, command, environment, ports,
        volumes, env_vars, labels, restart_policy, cpu_limit, memory_limit, network
    ) -> dict:
        docker_labels = labels or {}
        docker_labels['com.dockermate.managed'] = 'true'
        docker_labels['com.dockermate.version'] = '0.1.0'
        docker_labels['com.dockermate.created_at'] = datetime.now().isoformat()
        if environment:
            docker_labels['com.dockermate.environment'] = environment

        config = {
            'name': name,
            'image': image,
            'detach': True,
            'labels': docker_labels,
            'environment': env_vars or {},
        }
        if command:
            config['command'] = command
        if ports:
            config['ports'] = ports
        if volumes:
            config['volumes'] = volumes
        if restart_policy and restart_policy != 'no':
            config['restart_policy'] = self._build_restart_policy(restart_policy)
        if cpu_limit:
            config['nano_cpus'] = int(cpu_limit * 1e9)
        if memory_limit:
            config['mem_limit'] = memory_limit
        if network:
            config['network'] = network
        return config

    @docker_operation
    def create_container(
        self,
        name: str,
        image: str,
        command: Optional[str] = None,  # FEAT-021: Optional command override
        environment: Optional[str] = None,
        ports: Optional[Dict[str, int]] = None,
        volumes: Optional[Dict[str, Dict[str, str]]] = None,
        env_vars: Optional[Dict[str, str]] = None,
        labels: Optional[Dict[str, str]] = None,
        restart_policy: str = 'no',
        auto_start: bool = True,
        pull_if_missing: bool = True,
        cpu_limit: Optional[float] = None,
        memory_limit: Optional[int] = None,
        network: Optional[str] = None,
        ip: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Create a new container with validation and optional auto-start.
        
        TASK 7 FIX: Removed blocking health validation - now handled by
        async polling via get_container_health() endpoint.
        
        This is the primary container creation method. It:
        1. Validates creation request (name, hardware limits, etc.)
        2. Pulls image if missing and pull_if_missing=True
        3. Creates container via Docker SDK
        4. Auto-starts container if auto_start=True
        5. Syncs state to database with full metadata
        6. Returns immediately (no blocking health check)
        
        Args:
            name: Container name (must be unique)
            image: Docker image (e.g., 'nginx:latest')
            command: Override container CMD (e.g., 'sh -c "while true; do echo hello; sleep 10; done"')
            environment: Environment tag (e.g., 'dev', 'prod')
            ports: Port mappings {container_port: host_port}
            volumes: Volume mounts {host_path: {'bind': container_path, 'mode': 'rw'}}
            env_vars: Environment variables {key: value}
            labels: Container labels {key: value}
            restart_policy: Restart policy ('no', 'always', 'on-failure', 'unless-stopped')
            auto_start: Start container after creation (default: True)
            pull_if_missing: Pull image if not found locally (default: True)
            cpu_limit: CPU limit (cores, e.g., 1.5)
            memory_limit: Memory limit (bytes)
            network: Network to attach to (name or ID)
            ip: Fixed IPv4 address on that network (must be free and inside its subnet)
        
        Returns:
            dict: Container details including:
                - id: Docker container ID
                - name: Container name
                - state: Current state
                - ports: Port mappings (if any)
                - volumes: Volume mounts (if any)
                - env_vars: Environment variables (if any)
                - created_at: Creation timestamp
                - health_check_pending: True if auto_start enabled
        
        Raises:
            ValidationError: Invalid input or hardware limit exceeded
            ContainerOperationError: Docker operation failed
            DockerConnectionError: Cannot connect to Docker daemon
        
        Educational:
            - CLI equivalent: docker run [options] image
            - Auto-start matches Docker CLI default behavior
            - Returns immediately for better UX
            - Health check handled via separate polling endpoint
        """
        logger.info(f"Creating container: {name} from image: {image}")
        
        # Step 1: Validation
        self._validate_create_request(name, image, restart_policy)
        environment = normalize_environment(environment)
        self._check_container_limit()
        self._check_hardware_limits(cpu_limit, memory_limit)
        if ip:
            if not network:
                raise ValidationError("A fixed IP needs a network to put it on")
            from backend.services.network_manager import NetworkManager
            with NetworkManager() as net_manager:
                problem = net_manager.check_ip(network, ip)
            if problem:
                raise ValidationError(problem)
        
        # Step 2: Get Docker client
        client = get_docker_client()
        
        # Step 3: Check image availability
        self._ensure_image_available(client, image, pull_if_missing)

        # Step 4: Check name uniqueness
        self._check_name_unique(client, name)

        # Step 5: Prepare container configuration
        container_config = self._build_container_config(
            name, image, command, environment, ports,
            volumes, env_vars, labels, restart_policy, cpu_limit, memory_limit, network
        )

        # Step 6: Create container
        try:
            docker_container = client.containers.create(**container_config)
            logger.info(f"Container created: {name} (ID: {docker_container.short_id})")
            if ip:
                # Docker only takes a fixed IP when connecting, so re-attach with it before start
                net = client.networks.get(network)
                net.disconnect(docker_container)
                net.connect(docker_container, ipv4_address=ip)
        except APIError as e:
            raise ContainerOperationError(
                f"Failed to create container {name}: {e.explanation}"
            )
        
        # Step 7: Auto-start if requested
        if auto_start:
            try:
                docker_container.start()
                docker_container.reload()  # so the synced state/ports are the running ones
                logger.info(f"Container started: {name}")
            except APIError as e:
                logger.error(f"Failed to start container {name}: {e}")
                # Container created but failed to start - still sync to DB
        
        # Step 8: Remember the environment tag and describe the new container
        if environment:
            annotations.set_value(self.db, 'container', name, 'environment', environment)
        container_data = self._describe(docker_container, annotations.all_for(self.db, 'container'))
        
        # Step 9: Add flag for frontend health polling
        if auto_start:
            container_data['health_check_pending'] = True
            container_data['health_check_started_at'] = utcnow().isoformat()
        
        logger.info(f"Container creation complete: {name}")
        return container_data
    
    def _validate_create_request(self, name: str, image: str, restart_policy: str):
        """
        Validate container creation request.
        
        Args:
            name: Container name
            image: Docker image name
            restart_policy: Restart policy
        
        Raises:
            ValidationError: If validation fails
        
        Educational:
            - Fail-fast validation prevents wasted Docker API calls
            - Clear error messages help users fix issues quickly
            - Validates format and business rules
        """
        # Validate name format
        if not name or not name.strip():
            raise ValidationError("Container name cannot be empty")
        
        if len(name) > 255:
            raise ValidationError("Container name must be 255 characters or less")
        
        # Validate image format
        if not image or not image.strip():
            raise ValidationError("Image name cannot be empty")
        
        # Validate restart policy
        valid_policies = ['no', 'on-failure', 'always', 'unless-stopped']
        if restart_policy and restart_policy not in valid_policies:
            raise ValidationError(
                f"Invalid restart policy: {restart_policy}. "
                f"Must be one of: {', '.join(valid_policies)}"
            )
    
    def _check_container_limit(self) -> None:
        """Refuse to create another container once this hardware's limit for managed containers is reached."""
        hardware = get_hardware()
        if not hardware.max_containers:
            return
        managed = len(self.list_containers(all=True))
        if managed >= hardware.max_containers:
            raise ValidationError(
                f"Container limit reached: {managed} managed containers "
                f"(limit {hardware.max_containers} for the '{hardware.profile_name}' hardware profile)"
            )

    def _check_hardware_limits(self, cpu_limit: Optional[float], memory_limit: Optional[int]):
        """
        Validate resource limits against hardware profile.
        
        Args:
            cpu_limit: Requested CPU cores
            memory_limit: Requested memory in bytes
        
        Raises:
            ValidationError: If limits exceed hardware capacity
        
        Educational:
            - Prevents resource exhaustion on home lab hardware
            - Teaches importance of resource management
            - Shows how to calculate available resources
        """
        host_config = self._get_host_config()

        if cpu_limit:
            # Use total system CPU cores as the limit
            max_cpu = host_config.cpu_cores
            if cpu_limit > max_cpu:
                raise ValidationError(
                    f"CPU limit {cpu_limit} cores exceeds system total of {max_cpu} cores "
                    f"(hardware profile: '{host_config.profile_name}')"
                )

        if memory_limit:
            # Convert total RAM from GB to bytes
            max_memory = int(host_config.ram_gb * 1024 * 1024 * 1024)  # GB to bytes
            if memory_limit > max_memory:
                memory_mb = memory_limit / (1024 * 1024)
                max_mb = int(host_config.ram_gb * 1024)  # GB to MB
                raise ValidationError(
                    f"Memory limit {memory_mb:.0f}MB exceeds system total of {max_mb}MB "
                    f"(hardware profile: '{host_config.profile_name}')"
                )
    
    def _build_restart_policy(self, policy: str) -> Dict[str, Any]:
        """
        Build restart policy configuration for Docker SDK.
        
        Args:
            policy: Restart policy name
        
        Returns:
            dict: Restart policy configuration
        
        Educational:
            - Docker SDK requires specific format for restart policies
            - 'on-failure' allows optional MaximumRetryCount
            - Different from CLI flags (--restart)
        """
        if policy == 'on-failure':
            return {'Name': 'on-failure', 'MaximumRetryCount': 5}
        else:
            return {'Name': policy}
    
    # =========================================================================
    # HEALTH CHECK (NON-BLOCKING)
    # =========================================================================
    
    def get_container_health(self, name_or_id: str) -> Dict[str, Any]:
        """
        Get immediate container health status (non-blocking).
        
        TASK 7 FIX: New method for async health polling by frontend.
        Replaces blocking _validate_health_status() in create_container().
        
        Used by frontend polling to check post-creation health.
        Returns current state without waiting.
        
        Args:
            name_or_id: Container name or ID
        
        Returns:
            dict: Health status {
                'healthy': bool,
                'running': bool,
                'status': str,
                'exit_code': int or None,
                'error': str or None,
                'health': str or None,
                'uptime_seconds': int or None
            }
        
        Raises:
            ContainerNotFoundError: Container doesn't exist
            ContainerOperationError: Docker operation failed
        
        Educational:
            - Shows real-time container state
            - Teaches difference between "started" vs "healthy"
            - Helps debug configuration issues
            - Demonstrates async monitoring patterns
            - CLI equivalent: docker inspect <container> | jq '.State'
        """
        logger.debug(f"Checking health for container: {name_or_id}")
        
        container = self._get_container(name_or_id)

        # Latest state
        try:
            docker_container = container
            docker_container.reload()
            
            # Extract status information
            status = docker_container.status
            attrs = docker_container.attrs
            state = attrs.get('State', {})
            
            # Calculate uptime if running
            uptime_seconds = None
            if state.get('Running') and state.get('StartedAt'):
                started_at = self._parse_docker_timestamp(state.get('StartedAt'))
                if started_at:
                    uptime_seconds = int((utcnow() - started_at).total_seconds())
            
            health_status = {
                'healthy': status == 'running' and state.get('ExitCode', 0) == 0,
                'running': status == 'running',
                'status': status,
                'exit_code': state.get('ExitCode'),
                'error': state.get('Error'),
                'health': None,
                'uptime_seconds': uptime_seconds
            }
            
            # Check for health check status (if configured in image)
            health = state.get('Health', {})
            if health:
                health_status['health'] = health.get('Status', 'none')
                # Override healthy flag if health check exists
                if health.get('Status') in ['healthy', 'starting']:
                    health_status['healthy'] = health.get('Status') == 'healthy'
                elif health.get('Status') in ['unhealthy']:
                    health_status['healthy'] = False
            
            return health_status
            
        except NotFound:
            raise ContainerNotFoundError(
                f"Container '{name_or_id}' not found in Docker daemon"
            )
        except APIError as e:
            raise ContainerOperationError(
                f"Failed to check container health: {e.explanation}"
            )
    
    # =========================================================================
    # LOOKUP AND DESCRIBING (live from Docker; our notes come from annotations)
    # =========================================================================

    def _get_container(self, name_or_id: str):
        """The live Docker container (any container, managed or not), by name or ID."""
        try:
            return get_docker_client().containers.get(name_or_id)
        except NotFound:
            raise ContainerNotFoundError(f"Container '{name_or_id}' not found")
        except APIError as e:
            raise ContainerOperationError(f"Docker error looking up '{name_or_id}': {e.explanation}")

    def _is_managed(self, docker_container, notes: Optional[Dict[str, Dict[str, str]]] = None) -> bool:
        """Managed = created by DockerMate (label) or adopted by the user (note)."""
        if notes is None:
            notes = annotations.all_for(self.db, 'container')
        name = docker_container.name.lstrip('/')
        return annotations.is_managed(docker_container.labels, notes.get(name))

    def _get_managed(self, name_or_id: str):
        """The live Docker container, but only if DockerMate manages it (actions need this)."""
        docker_container = self._get_container(name_or_id)
        if not self._is_managed(docker_container):
            raise ContainerNotFoundError(f"Container '{name_or_id}' is not managed by DockerMate")
        return docker_container

    def _resolve_managed(self, name_or_id: str) -> SimpleNamespace:
        """A small handle (container_id, name, image_name) for the update/rollback flows."""
        docker_container = self._get_managed(name_or_id)
        return SimpleNamespace(
            container_id=docker_container.id,
            name=docker_container.name.lstrip('/'),
            image_name=docker_container.attrs.get('Config', {}).get('Image', ''),
        )

    @staticmethod
    def _environment_of(labels: Optional[Dict[str, str]], notes: Optional[Dict[str, str]]) -> Optional[str]:
        """dev/test/prod from our note, else from the label set when DockerMate created it."""
        notes = notes or {}
        raw = notes['environment'] if 'environment' in notes else (labels or {}).get('com.dockermate.environment')
        return normalize_environment(raw, strict=False)

    def _is_protected(self, docker_container, notes: Optional[Dict[str, Dict[str, str]]] = None) -> bool:
        """A managed container in the 'prod' environment: destructive actions need its name repeated."""
        if notes is None:
            notes = annotations.all_for(self.db, 'container')
        name = docker_container.name.lstrip('/')
        return (self._is_managed(docker_container, notes)
                and self._environment_of(docker_container.labels, notes.get(name)) == PROTECTED_ENVIRONMENT)

    def require_confirm(self, name_or_id: str, confirm: Optional[str]) -> None:
        """Refuse an action on a protected (prod) container unless the caller repeats its name."""
        docker_container = self._get_container(name_or_id)
        name = docker_container.name.lstrip('/')
        if self._is_protected(docker_container) and confirm != name:
            raise ValidationError(
                f"'{name}' is protected (environment: prod). Repeat its name to confirm: confirm={name}"
            )

    def _rollbackable_names(self) -> set:
        """Container names that have an update a rollback can undo (same rule rollback_container uses)."""
        from backend.models.update_history import UpdateHistory
        rows = (
            self.db.query(UpdateHistory.container_name)
            .filter(UpdateHistory.status == 'success')
            .filter(UpdateHistory.old_image_id.isnot(None) | (UpdateHistory.old_image != UpdateHistory.new_image))
            .distinct()
        )
        return {row.container_name for row in rows}

    def _image_info(self) -> Dict[str, Any]:
        """For the outdated check: tag -> image id of the images on this host, and the image ids the last
        update check flagged as having a newer version in the registry."""
        tag_ids: Dict[str, str] = {}
        try:
            for image in get_docker_client().images.list():
                for tag in image.tags:
                    tag_ids[tag] = image.id
        except Exception as e:
            logger.warning(f"Could not read images for the outdated check: {e}")
        flagged = {image_id for image_id, values in annotations.all_for(self.db, 'image').items()
                   if values.get('update_available') == 'true'}
        return {'tag_ids': tag_ids, 'flagged': flagged}

    @staticmethod
    def _image_status(config_image: str, image_id: str, info: Optional[Dict[str, Any]]) -> Dict[str, bool]:
        """image_outdated: the tag now points at a newer image already on this host, so the container
        (still on the old one) needs recreating. update_available: the registry has a newer one."""
        if not info or not image_id:
            return {'image_outdated': False, 'update_available': False}
        repository, tag = split_image_ref(config_image or '')
        current = info['tag_ids'].get(f"{repository}:{tag}") if tag else None
        outdated = bool(current) and current != image_id
        flagged = image_id.removeprefix('sha256:') in info['flagged']
        return {'image_outdated': outdated, 'update_available': flagged and not outdated}

    def _describe(self, docker_container, notes: Dict[str, Dict[str, str]],
                  rollbackable: frozenset = frozenset(), image_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """One container as the API/UI shape, read live from Docker (plus our notes)."""
        attrs = docker_container.attrs
        config = attrs.get('Config', {})
        state = attrs.get('State', {})
        host_config = attrs.get('HostConfig', {})
        name = docker_container.name.lstrip('/')
        labels = docker_container.labels or {}
        managed = annotations.is_managed(labels, notes.get(name))

        ports_list = self._extract_port_list(attrs.get('NetworkSettings', {}))
        volumes_list = [
            {
                'source': m.get('Source', ''),
                'destination': m.get('Destination', ''),
                'mode': m.get('Mode', ''),
                'type': m.get('Type', ''),
                'rw': m.get('RW', True),
            }
            for m in attrs.get('Mounts', [])
        ]
        nano_cpus = host_config.get('NanoCpus', 0)

        def docker_time(value):  # Docker's "never happened" timestamp starts with year 0001
            return None if not value or value.startswith('0001') else value

        running = bool(state.get('Running'))
        return {
            'id': docker_container.id,
            'container_id': docker_container.id,
            'name': name,
            'state': docker_container.status,
            'managed': managed,
            'environment': self._environment_of(labels, notes.get(name)) if managed else None,
            'image_name': config.get('Image', ''),
            'ports': ports_list,
            'ports_json': json.dumps(ports_list),
            'volumes': volumes_list,
            'env_vars': config.get('Env') or [],
            'command': config.get('Cmd'),
            'labels': labels,
            'restart_policy': host_config.get('RestartPolicy', {}).get('Name', 'no'),
            'cpu_limit': nano_cpus / 1e9 if nano_cpus else None,
            'memory_limit': host_config.get('Memory', 0) or None,
            'cpu_usage': None,
            'memory_usage': None,
            'auto_start': False,
            'created_at': attrs.get('Created'),
            'started_at': docker_time(state.get('StartedAt')) if running else None,
            'stopped_at': None if running else docker_time(state.get('FinishedAt')),
            'updated_at': None,
            'rollback_available': name in rollbackable,
            **self._image_status(config.get('Image', ''), attrs.get('Image') or '', image_info),
        }

    # =========================================================================
    # READ OPERATIONS
    # =========================================================================

    def get_container(self, name_or_id: str) -> Dict[str, Any]:
        """One container by name or ID, read live. CLI equivalent: docker inspect <container>"""
        docker_container = self._get_container(name_or_id)
        return self._describe(docker_container, annotations.all_for(self.db, 'container'),
                              frozenset(self._rollbackable_names()), self._image_info())

    def _list(self, all: bool, environment: Optional[str], state: Optional[str],
              managed_only: bool = False, unmanaged_only: bool = False) -> List[Dict[str, Any]]:
        notes = annotations.all_for(self.db, 'container')
        rollbackable = frozenset(self._rollbackable_names())
        image_info = self._image_info()
        environment = normalize_environment(environment, strict=False) if environment else None

        result = []
        for docker_container in get_docker_client().containers.list(all=all):
            data = self._describe(docker_container, notes, rollbackable, image_info)
            if managed_only and not data['managed']:
                continue
            if unmanaged_only and data['managed']:
                continue
            # The environment filter only applies to managed containers; external ones have no environment
            if environment and data['managed'] and data['environment'] != environment:
                continue
            if state and data['state'] != state:
                continue
            result.append(data)
        return result

    def list_containers(
        self,
        all: bool = True,
        environment: Optional[str] = None,
        state: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Containers DockerMate manages. CLI equivalent: docker ps -a --filter label=com.dockermate.managed=true"""
        return self._list(all, environment, state, managed_only=True)

    def list_all_docker_containers(
        self,
        all: bool = True,
        environment: Optional[str] = None,
        managed_only: bool = False,
        unmanaged_only: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Every container on the host with a 'managed' flag. DockerMate's own container shows
        up as external (no action buttons), which keeps it safe from accidental damage.
        CLI equivalent: docker ps -a
        """
        return self._list(all, environment, None, managed_only=managed_only, unmanaged_only=unmanaged_only)

    def used_host_ports(self, exclude_container: Optional[str] = None) -> Dict[int, str]:
        """Host ports claimed by containers that are running or about to run: {port: container name}."""
        claimed: Dict[int, str] = {}
        for docker_container in get_docker_client().containers.list(all=True):
            if docker_container.status not in ('running', 'created', 'restarting', 'paused'):
                continue
            if exclude_container and exclude_container in (docker_container.id, docker_container.name.lstrip('/')):
                continue
            bindings = docker_container.attrs.get('HostConfig', {}).get('PortBindings') or {}
            for host_bindings in bindings.values():
                for binding in host_bindings or []:
                    try:
                        claimed[int(binding.get('HostPort', 0))] = docker_container.name.lstrip('/')
                    except (TypeError, ValueError):
                        continue
        return claimed

    # =========================================================================
    # ADOPT (a note; Docker is unchanged)
    # =========================================================================

    @docker_operation
    def import_container(self, container_id: str) -> Dict[str, Any]:
        """
        Adopt an external container: DockerMate starts managing it. Nothing changes in Docker,
        so the adoption is only a note and does not survive deleting DockerMate's database
        (containers DockerMate created carry a label and do).

        Raises:
            ContainerNotFoundError: no such container
            ContainerOperationError: it is DockerMate itself, or is already managed
        """
        docker_container = self._get_container(container_id)
        name = docker_container.name.lstrip('/')
        if name in ('dockermate', 'dockermate-dev', 'dockermate-prod'):
            raise ContainerOperationError("Cannot import the DockerMate container itself")
        if self._is_managed(docker_container):
            raise ContainerOperationError(f"Container '{name}' is already managed by DockerMate")

        annotations.set_value(self.db, 'container', name, 'managed', 'true')
        logger.info(f"Adopted external container: {name}")
        return {
            'container_id': docker_container.id,
            'name': name,
            'image_name': docker_container.attrs.get('Config', {}).get('Image', ''),
            'state': docker_container.status,
            'status': 'imported',
        }

    # =========================================================================
    # UPDATE OPERATION
    # =========================================================================

    def update_container(self, name_or_id: str, **kwargs) -> Dict[str, Any]:
        """
        Update container metadata: the environment tag (a note). Docker cannot change
        labels in place, so label updates are not supported.
        """
        unsupported = set(kwargs) - {'labels', 'environment'}
        if unsupported:
            raise ValidationError(
                f"Unsupported update fields: {', '.join(sorted(unsupported))}. "
                f"Only 'environment' can be changed in place"
            )
        if 'labels' in kwargs:
            raise ValidationError("Label updates not yet implemented (Phase 2)")

        docker_container = self._get_managed(name_or_id)
        if 'environment' in kwargs:
            environment = normalize_environment(kwargs['environment'])
            annotations.set_value(self.db, 'container', docker_container.name.lstrip('/'), 'environment', environment or '')
        return self._describe(docker_container, annotations.all_for(self.db, 'container'),
                              frozenset(self._rollbackable_names()))

    # =========================================================================
    # RECREATE CORE  (shared by update / retag / reconfigure / rollback)
    # =========================================================================

    @staticmethod
    def _split_networks(networks: List[str]) -> tuple:
        """Return (network_for_create, networks_to_connect_after).

        Custom networks go first so a container that lived only on a user
        network is not silently attached to the default bridge.
        """
        ordered = sorted(networks, key=lambda n: n == 'bridge')
        if not ordered or ordered[0] == 'bridge':
            return None, ordered
        return ordered[0], ordered[1:]

    def _replace_container(self, client, old_docker, name: str, image: str, cfg: dict):
        """
        Swap a container for a fresh one built from ``cfg`` + ``image``.

        The old container is stopped and renamed to ``<name>-old`` first and
        only removed once the new one is running. If anything fails the new
        container is removed and the old one is renamed back (and restarted if
        it was running), so a failed update never loses the container.

        Fixed IPs are kept. Known limit: network aliases are not preserved.
        """
        was_running = old_docker.status == 'running'
        backup_name = f"{name}-old"
        try:
            if was_running:
                old_docker.stop(timeout=10)
            old_docker.rename(backup_name)
        except APIError as e:
            raise ContainerOperationError(f"Failed to stop container '{name}': {e.explanation}")

        new_docker = None
        try:
            first_net, other_nets = self._split_networks(cfg.get('networks', []))
            body = self._build_recreate_body(client, old_docker, image, cfg, first_net)
            new_docker = client.containers.get(client.api.create_container_from_config(body, name)['Id'])
            ips = cfg.get('ips') or {}
            if first_net and ips.get(first_net):
                net = client.networks.get(first_net)  # fixed IPs are only set when connecting
                net.disconnect(new_docker)
                net.connect(new_docker, ipv4_address=ips[first_net])
            for net_name in other_nets:
                client.networks.get(net_name).connect(new_docker, ipv4_address=ips.get(net_name))
            new_docker.start()
        except Exception as e:
            detail = (e.explanation or str(e)) if isinstance(e, APIError) else str(e)
            logger.error(f"Recreate of '{name}' failed, restoring old container: {detail}")
            if new_docker is not None:
                try:
                    new_docker.remove(force=True)
                except Exception as cleanup_err:
                    logger.warning(f"Could not remove failed container for '{name}': {cleanup_err}")
            try:
                old_docker.rename(name)
                if was_running:
                    old_docker.start()
            except Exception as restore_err:
                logger.error(f"Could not restore old container '{backup_name}' as '{name}': {restore_err}")
            raise ContainerOperationError(f"Failed to recreate container: {detail}")

        try:
            old_docker.remove()
        except APIError as e:
            logger.warning(f"New '{name}' is running but old container '{backup_name}' was not removed: {e.explanation}")
        return new_docker

    def _image_digest(self, client, image_ref: str) -> Optional[str]:
        """First RepoDigest of a local image, or None."""
        try:
            digests = client.images.get(image_ref).attrs.get('RepoDigests', [])
            return digests[0] if digests else None
        except Exception:
            return None

    # =========================================================================
    # IMAGE-UPDATE / RETAG OPERATIONS  (Sprint 3 Phase 2, FEAT-013)
    # =========================================================================

    def _swap_image(self, name_or_id: str, new_tag: Optional[str]) -> Dict[str, Any]:
        """
        Pull ``repo:new_tag`` (or the current tag when None) and recreate the
        container on it. An UpdateHistory row stores the old image ID, so
        rollback works even when the tag has moved.
        """
        target = self._resolve_managed(name_or_id)
        client = get_docker_client()

        try:
            old_docker = client.containers.get(target.container_id)
        except NotFound:
            raise ContainerNotFoundError(f"Container '{name_or_id}' not found in Docker daemon")

        cfg = self._read_docker_recreate_config(old_docker.attrs)
        old_image_name = old_docker.attrs.get('Config', {}).get('Image', target.image_name)
        repo, current_tag = split_image_ref(old_image_name)
        tag = new_tag or current_tag
        if tag is None:
            raise ValidationError(
                f"'{target.name}' is pinned to an image digest ({old_image_name}), so there is no tag to update. "
                "Retag it to a tag instead.")
        new_image_name = f"{repo}:{tag}"
        old_image_id = old_docker.attrs.get('Image')
        old_digest = self._image_digest(client, old_image_id) if old_image_id else None

        def fail(error: Exception, message: str):
            self._record_update_history(target, old_image_name, new_image_name,
                                        old_image_id=old_image_id, status='failed', error=str(error))
            raise ContainerOperationError(message)

        logger.info(f"Pulling {new_image_name} for {target.name}…")
        try:
            new_image_obj = client.images.pull(repo, tag=tag)
            new_digest = new_image_obj.attrs.get('RepoDigests', [None])[0]
        except APIError as e:
            fail(e, f"Pull failed: {e.explanation}")

        try:
            new_docker = self._replace_container(client, old_docker, target.name, new_image_name, cfg)
        except ContainerOperationError as e:
            fail(e, str(e))

        new_docker.reload()
        self._record_update_history(
            target, old_image_name, new_image_name, old_image_id=old_image_id,
            old_digest=old_digest, new_digest=new_digest, status='success'
        )

        logger.info(f"Container '{target.name}' now on {new_image_name} (was {old_image_name})")
        return {
            'container_id': new_docker.id,
            'name': target.name,
            'old_image': old_image_name,
            'new_image': new_image_name,
            'status': 'success',
        }

    @docker_operation
    def update_container_image(self, name_or_id: str) -> Dict[str, Any]:
        """
        Pull the latest image for a managed container's current tag and recreate it.

        Returns:
            dict with keys: container_id, name, old_image, new_image, status

        Raises:
            ContainerNotFoundError | ContainerOperationError | ValidationError
        """
        return self._swap_image(name_or_id, None)

    @docker_operation
    def retag_container(self, name_or_id: str, new_tag: str) -> Dict[str, Any]:
        """
        Change a managed container's image tag (e.g. "1.29", "latest") and recreate it.

        Same flow as update_container_image(); only the pull target differs.

        Returns:
            dict: { container_id, name, old_image, new_image, status }

        Raises:
            ContainerNotFoundError | ContainerOperationError | ValidationError
        """
        return self._swap_image(name_or_id, new_tag)

    # =========================================================================
    # CONTAINER RECONFIGURE OPERATION  (Sprint 5 - FEATURE-003)
    # =========================================================================

    @docker_operation
    def recreate_container(
        self,
        name_or_id: str,
        ports: Optional[Dict[str, Any]] = None,
        volumes: Optional[List[str]] = None,
        environment: Optional[Dict[str, str]] = None,
        networks: Optional[List[str]] = None,
        restart_policy: Optional[str] = None,
        cpu_limit: Optional[float] = None,
        memory_limit: Optional[int] = None,
        labels: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Recreate a container with new configuration (Sprint 5 - FEATURE-003).

        Only the fields passed are overridden; the rest is read from the live
        container. Docker cannot change these in place, so the container is
        swapped via _replace_container() (old one restored if the swap fails).

        Args:
            name_or_id: Container name or ID
            ports: {"container_port/protocol": [{"HostPort": "host_port"}]}
            volumes: ["/host/path:/container/path:rw"]
            environment: {"KEY": "value"}
            networks: Network names to connect to
            restart_policy: "no", "always", "unless-stopped" or "on-failure"
            cpu_limit: CPU limit in cores (e.g. 1.5)
            memory_limit: Memory limit in bytes
            labels: Labels to merge in

        Returns:
            dict: container_id, name, changes, old_container_id, status, message

        Raises:
            ContainerNotFoundError | ContainerOperationError | ValidationError

        CLI Equivalent:
            docker stop <c> && docker rm <c> && docker run [new config] <image>
        """
        target = self._resolve_managed(name_or_id)
        client = get_docker_client()

        try:
            old_docker = client.containers.get(target.container_id)
        except NotFound:
            raise ContainerNotFoundError(f"Container '{name_or_id}' not found in Docker daemon")

        cfg = self._read_docker_recreate_config(old_docker.attrs)
        image = old_docker.attrs.get('Config', {}).get('Image', target.image_name)
        changes = self._apply_recreate_overrides(
            cfg, ports, volumes, environment, networks, restart_policy, cpu_limit, memory_limit, labels
        )

        logger.info(f"Reconfiguring container '{target.name}': {', '.join(changes) or 'no changes'}")
        new_docker = self._replace_container(client, old_docker, target.name, image, cfg)

        new_docker.reload()

        logger.info(f"Container '{target.name}' reconfigured successfully. Changes: {', '.join(changes)}")
        return {
            'container_id': new_docker.id,
            'name': target.name,
            'changes': changes,
            'old_container_id': target.container_id,
            'status': 'success',
            'message': f"Container reconfigured: {', '.join(changes)}",
        }

    # =========================================================================
    # ROLLBACK OPERATION  (Sprint 3)
    # =========================================================================

    @docker_operation
    def rollback_container(self, name_or_id: str) -> Dict[str, Any]:
        """
        Roll a container back to the image it had before its last update/retag.

        Uses the old image ID saved in UpdateHistory, so it still works when a
        tag such as ``latest`` has since moved to the new image: the old image
        is re-tagged with its original name, then the container is recreated.

        Returns:
            dict with keys: container_id, name, rolled_back_to, status

        Raises:
            ContainerNotFoundError | ContainerOperationError | ValidationError
        """
        from backend.models.update_history import UpdateHistory

        target = self._resolve_managed(name_or_id)
        # Reconfigure rows (same image, no saved ID) are not rollback targets.
        history = (
            self.db.query(UpdateHistory)
            .filter(UpdateHistory.container_name == target.name)
            .filter(UpdateHistory.status == 'success')
            .filter(UpdateHistory.old_image_id.isnot(None) | (UpdateHistory.old_image != UpdateHistory.new_image))
            .order_by(UpdateHistory.updated_at.desc(), UpdateHistory.id.desc())
            .first()
        )
        if not history:
            raise ValidationError(f"No update history found for '{target.name}' — nothing to roll back")

        target_image = history.old_image
        client = get_docker_client()

        try:
            old_image_obj = client.images.get(history.old_image_id or target_image)
        except NotFound:
            raise ContainerOperationError(
                f"Rollback image '{target_image}' no longer exists locally. Cannot roll back."
            )
        # Point the original name back at the old image so the container keeps a readable image name.
        repo, tag = split_image_ref(target_image)
        try:
            if tag:  # a digest-pinned name has no tag to restore
                old_image_obj.tag(repo, tag)
        except APIError as e:
            raise ContainerOperationError(f"Could not restore tag '{target_image}': {e.explanation}")

        try:
            current_docker = client.containers.get(target.container_id)
        except NotFound:
            raise ContainerNotFoundError(f"Container '{name_or_id}' not in Docker daemon")

        cfg = self._read_docker_recreate_config(current_docker.attrs)
        current_image = current_docker.attrs.get('Config', {}).get('Image', target.image_name)
        current_image_id = current_docker.attrs.get('Image')

        new_docker = self._replace_container(client, current_docker, target.name, target_image, cfg)

        new_docker.reload()

        history.status = 'rolled_back'
        self.db.commit()
        self._record_update_history(
            target, current_image, target_image, old_image_id=current_image_id,
            old_digest=history.new_digest, new_digest=history.old_digest, status='success'
        )

        logger.info(f"Container '{target.name}' rolled back to {target_image}")
        return {
            'container_id': new_docker.id,
            'name': target.name,
            'rolled_back_to': target_image,
            'status': 'success',
        }

    # =========================================================================
    # HELPER: record update history
    # =========================================================================

    def _record_update_history(self, target, old_image: str, new_image: str,
                               old_image_id: str = None, old_digest: str = None,
                               new_digest: str = None, status: str = 'success', error: str = None):
        """Write a single UpdateHistory row."""
        from backend.models.update_history import UpdateHistory
        record = UpdateHistory(
            container_id=target.container_id,
            container_name=target.name,
            old_image=old_image,
            new_image=new_image,
            old_image_id=old_image_id,
            old_digest=old_digest,
            new_digest=new_digest,
            status=status,
            error_message=error
        )
        self.db.add(record)
        self.db.commit()

    # =========================================================================
    # DELETE OPERATION
    # =========================================================================

    @docker_operation
    def delete_container(
        self,
        name_or_id: str,
        force: bool = False,
        remove_volumes: bool = False
    ) -> Dict[str, str]:
        """
        Remove a container (and our notes about it).

        Raises:
            ContainerNotFoundError: not found, or not managed by DockerMate
            ValidationError: running and force is False
            ContainerOperationError: Docker refused

        CLI equivalent: docker rm [-f] [-v] <container>
        """
        logger.info(f"Deleting container: {name_or_id} (force={force}, remove_volumes={remove_volumes})")
        docker_container = self._get_managed(name_or_id)
        name = docker_container.name.lstrip('/')

        if docker_container.status == 'running' and not force:
            raise ValidationError(f"Container '{name_or_id}' is running. Stop it first or use force=True")
        try:
            docker_container.remove(force=force, v=remove_volumes)
        except NotFound:
            logger.warning(f"Container {name_or_id} not found in Docker (already removed)")
        except APIError as e:
            raise ContainerOperationError(f"Failed to remove container {name_or_id}: {e.explanation}")

        annotations.forget(self.db, 'container', name)
        return {
            'status': 'removed',
            'name': name,
            'message': f"Container '{name}' successfully removed"
        }

    # =========================================================================
    # LIFECYCLE OPERATIONS
    # =========================================================================

    def _lifecycle(self, name_or_id: str, verb: str, act) -> Dict[str, Any]:
        """Run start/stop/restart on a managed container and return its fresh state."""
        docker_container = self._get_managed(name_or_id)
        try:
            act(docker_container)
            docker_container.reload()
        except NotFound:
            raise ContainerNotFoundError(f"Container '{name_or_id}' not found in Docker daemon")
        except APIError as e:
            raise ContainerOperationError(f"Failed to {verb} container {name_or_id}: {e.explanation}")
        logger.info(f"Container {verb}: {name_or_id}")
        return self._describe(docker_container, annotations.all_for(self.db, 'container'),
                              frozenset(self._rollbackable_names()))

    @docker_operation
    def start_container(self, name_or_id: str) -> Dict[str, Any]:
        """Start a stopped container (a running one is left alone). CLI equivalent: docker start <container>"""
        def act(c):
            if c.status != 'running':
                c.start()
        return self._lifecycle(name_or_id, 'start', act)

    @docker_operation
    def stop_container(self, name_or_id: str, timeout: int = 10) -> Dict[str, Any]:
        """Stop a running container: SIGTERM, then SIGKILL after *timeout* seconds. CLI: docker stop -t <timeout> <container>"""
        def act(c):
            if c.status == 'running':
                c.stop(timeout=timeout)
        return self._lifecycle(name_or_id, 'stop', act)

    @docker_operation
    def restart_container(self, name_or_id: str, timeout: int = 10) -> Dict[str, Any]:
        """Restart a container. CLI equivalent: docker restart -t <timeout> <container>"""
        return self._lifecycle(name_or_id, 'restart', lambda c: c.restart(timeout=timeout))
