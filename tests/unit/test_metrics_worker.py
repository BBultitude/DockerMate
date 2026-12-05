from unittest.mock import MagicMock, patch

from backend.services.metrics_worker import MetricsWorker


def test_worker_reconnects_to_docker_when_it_was_not_ready_at_start():
    with patch('backend.services.metrics_worker.HealthCollector') as collector_class:
        collector = collector_class.return_value
        collector.client = None
        worker = MetricsWorker(interval_seconds=60)

        worker._run_collection_cycle(MagicMock())

        collector.connect.assert_called_once()
        collector.collect_container_metrics.assert_called_once()


def test_worker_starts_even_when_docker_is_down():
    with patch('backend.services.metrics_worker.HealthCollector') as collector_class, \
            patch('backend.services.metrics_worker.threading.Thread') as thread:
        collector_class.return_value.client = None
        worker = MetricsWorker()

        worker.start()

        assert worker.running
        thread.return_value.start.assert_called_once()
