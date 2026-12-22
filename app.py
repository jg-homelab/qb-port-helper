#!/usr/bin/env python3
"""
PIA qBittorrent Port Helper

Monitors the PIA WireGuard port file and automatically updates qBittorrent's
listening port via the WebUI API when the port changes.
"""

import os
import sys
import time
import json
import requests
from typing import Optional
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from loguru import logger


class QBittorrentAPI:
    """Handle qBittorrent WebUI API interactions."""
    
    def __init__(self, host: str, username: str = None, password: str = None, disable_auth: bool = False):
        self.host = host.rstrip('/')
        self.username = username
        self.password = password
        self.disable_auth = disable_auth
        self.session = requests.Session()
        self.logged_in = False
        
    def login(self) -> bool:
        """Login to qBittorrent WebUI."""
        if self.disable_auth:
            logger.info("Authentication disabled, skipping login")
            self.logged_in = True
            return True
            
        try:
            response = self.session.post(
                f"{self.host}/api/v2/auth/login",
                data={"username": self.username, "password": self.password},
                timeout=10
            )
            
            if response.status_code == 200 and response.text == "Ok.":
                self.logged_in = True
                logger.info("Successfully logged in to qBittorrent")
                return True
            else:
                logger.error(f"Failed to login to qBittorrent: {response.text}")
                return False
                
        except requests.exceptions.RequestException as e:
            logger.error(f"Error connecting to qBittorrent: {e}")
            return False
    
    def get_preferences(self) -> Optional[dict]:
        """Get current qBittorrent preferences."""
        if not self.logged_in:
            if not self.login():
                return None
                
        try:
            response = self.session.get(f"{self.host}/api/v2/app/preferences", timeout=10)
            if response.status_code == 200:
                return response.json()
            else:
                logger.error(f"Failed to get preferences: {response.status_code}")
                return None
                
        except requests.exceptions.RequestException as e:
            logger.error(f"Error getting preferences: {e}")
            return None
    
    def set_port(self, port: int) -> bool:
        """Set the listening port in qBittorrent."""
        if not self.logged_in:
            if not self.login():
                return False
                
        preferences = {
            "listen_port": port,
            "upnp": False,  # Disable UPnP when using VPN
            "random_port": False
        }
        
        try:
            response = self.session.post(
                f"{self.host}/api/v2/app/setPreferences",
                data={"json": json.dumps(preferences)},
                timeout=10
            )
            
            if response.status_code == 200:
                logger.info(f"Successfully set qBittorrent port to {port}")
                return True
            else:
                logger.error(f"Failed to set port: {response.status_code}")
                return False
                
        except requests.exceptions.RequestException as e:
            logger.error(f"Error setting port: {e}")
            return False

    def set_preferences(self, preferences: dict) -> bool:
        """Set arbitrary qBittorrent preferences."""
        if not self.logged_in and not self.login():
            return False
        try:
            response = self.session.post(
                f"{self.host}/api/v2/app/setPreferences",
                data={"json": json.dumps(preferences)},
                timeout=10
            )
        except requests.exceptions.RequestException as e:
            logger.error(f"Error setting {preferences}: {e}")
            return False
        if response.status_code != 200:
            logger.error(f"Failed to set {preferences}: {response.status_code}")
            return False
        return True

    def get_dht_nodes(self) -> Optional[int]:
        """Number of DHT nodes qBittorrent knows, or None if it can't be read."""
        try:
            response = self.session.get(f"{self.host}/api/v2/transfer/info", timeout=10)
            if response.status_code != 200:
                return None
            return int(response.json()["dht_nodes"])
        except (requests.exceptions.RequestException, KeyError, TypeError, ValueError):
            return None


    def reannounce_public(self) -> Optional[int]:
        """Announce every active torrent that is not private.

        Returns how many, or None if qBittorrent could not be asked. Private
        torrents don't use DHT, so its recovery is no reason to announce them.
        qBittorrent 4 doesn't say which are private, so there it does nothing.
        """
        idle = ("stopped", "paused", "queued", "checking", "error", "missingFiles", "moving")
        try:
            response = self.session.get(f"{self.host}/api/v2/torrents/info", timeout=10)
            if response.status_code != 200:
                logger.error(f"Failed to list torrents: {response.status_code}")
                return None
            hashes = [
                t["hash"] for t in response.json()
                if "private" in t and not t["private"] and not t.get("state", "").startswith(idle)
            ]
            if hashes:
                response = self.session.post(
                    f"{self.host}/api/v2/torrents/reannounce",
                    data={"hashes": "|".join(hashes)},
                    timeout=10
                )
                if response.status_code != 200:
                    logger.error(f"Failed to reannounce torrents: {response.status_code}")
                    return None
            return len(hashes)
        except (requests.exceptions.RequestException, KeyError, ValueError) as e:
            logger.error(f"Error reannouncing torrents: {e}")
            return None


class PortFileHandler(FileSystemEventHandler):
    """Handle port file changes."""
    
    def __init__(self, port_file_path: str, qb_api: QBittorrentAPI):
        self.port_file_path = port_file_path
        self.qb_api = qb_api
        self.last_port = None
        
    def on_modified(self, event):
        """Handle file modification events."""
        if event.src_path == self.port_file_path and not event.is_directory:
            self.update_port()
    
    def on_created(self, event):
        """Handle file creation events."""
        if event.src_path == self.port_file_path and not event.is_directory:
            self.update_port()
    
    def update_port(self):
        """Read the port file and update qBittorrent if the port changed."""
        try:
            
            if not os.path.exists(self.port_file_path):
                logger.warning(f"Port file {self.port_file_path} does not exist")
                return
                
            with open(self.port_file_path, 'r') as f:
                port_str = f.read().strip()
                
            if not port_str:
                # If we had a port before and now the file is empty, don't clear it
                if self.last_port is not None:
                    logger.warning(f"Port file is empty but previous port was {self.last_port}. Not clearing port from qBittorrent.")
                else:
                    logger.warning("Port file is empty")
                return
                
            try:
                port = int(port_str)
            except ValueError:
                logger.error(f"Invalid port number in file: {port_str}")
                return
                
            if port == self.last_port:
                logger.debug(f"Port unchanged: {port}")
                return
                
            logger.info(f"Port changed from {self.last_port} to {port}")
            
            if self.qb_api.set_port(port):
                self.last_port = port
            else:
                logger.error("Failed to update qBittorrent port")
                
        except Exception as e:
            logger.error(f"Error reading port file: {e}")

    def reconcile(self, current_port: Optional[int]):
        """Set the port again if qBittorrent isn't listening on the one in the file.

        The file watcher only fires on changes, so an update that failed (for
        example because qBittorrent was still starting) would never be retried.
        """
        try:
            with open(self.port_file_path, 'r') as f:
                port = int(f.read().strip())
        except (OSError, ValueError):
            return  # missing, empty or half-written: the next pass looks again

        if port != current_port:
            logger.info(f"qBittorrent listens on {current_port}, port file says {port}. Updating...")
            if self.qb_api.set_port(port):
                self.last_port = port


class DhtRecovery:
    """Bootstrap qBittorrent's DHT again when it is stuck at zero nodes.

    Two things leave it there: changing the listening port drops the nodes and
    does not look for new ones, and a bootstrap name lookup that failed (VPN
    still down) is not tried again.
    """

    MAX_WAIT = 3600
    # Announce once DHT is well connected, or after this long with fewer nodes.
    ENOUGH_NODES = 50
    SETTLE_SECONDS = 60

    def __init__(self, qb_api: QBittorrentAPI, port_file_path: str, after: int):
        self.qb_api = qb_api
        self.port_file_path = port_file_path
        self.after = after
        self.wait = after
        self.stuck_since = None
        self.must_enable = False
        self.recovering = False
        self.back_since = None

    def _enable(self):
        # Until this succeeds DHT is off because of us, so it is retried.
        self.must_enable = not self.qb_api.set_preferences({"dht": True})

    def check(self, prefs: dict, now: float):
        if self.must_enable:
            self._enable()
            return
        # A forwarded port is the sign that the VPN is up. Without one, or with
        # DHT switched off by the user, there is nothing to recover.
        try:
            with open(self.port_file_path, 'r') as f:
                vpn_up = bool(f.read().strip())
        except OSError:
            vpn_up = False
        if not vpn_up or not prefs.get("dht"):
            self.stuck_since = None
            return

        nodes = self.qb_api.get_dht_nodes()
        if nodes is None:
            return
        if nodes > 0:
            self.stuck_since = None
            self.wait = self.after
            if self.back_since is None:
                self.back_since = now
            settled = nodes >= self.ENOUGH_NODES or now - self.back_since >= self.SETTLE_SECONDS
            if self.recovering and settled:
                # Torrents announced while DHT was empty found few peers and
                # would wait for their next interval.
                count = self.qb_api.reannounce_public()
                if count is not None:
                    self.recovering = False
                    logger.info(f"DHT is back with {nodes} nodes, reannounced {count} torrents")
            return
        self.back_since = None
        if self.stuck_since is None:
            self.stuck_since = now
        if now - self.stuck_since < self.wait:
            return

        logger.warning(f"DHT has had no nodes for {int(now - self.stuck_since)}s, bootstrapping it again")
        self.recovering = True
        bootstrap = prefs.get("dht_bootstrap_nodes") or ""
        if bootstrap != bootstrap.swapcase():
            # libtorrent only looks the names up again when the setting changes,
            # and it remembers failed lookups by exact name. DNS ignores case,
            # so swapping it gives the same servers under names not yet tried.
            self.qb_api.set_preferences({"dht_bootstrap_nodes": bootstrap.swapcase()})
        else:
            # Older qBittorrent has no such setting, and a list of bare IPs has
            # no case. Off and on recovers from a port change, but not from a
            # failed lookup. Turn it on even if "off" seems to have failed: the
            # request may have been applied and only its answer lost.
            self.must_enable = True
            self.qb_api.set_preferences({"dht": False})
            time.sleep(3)  # let qBittorrent apply "off" before "on"
            self._enable()
        self.stuck_since = now
        self.wait = min(self.wait * 2, max(self.after, self.MAX_WAIT))


def bind_interface(qb_api: QBittorrentAPI, prefs: dict, interface: str):
    """Keep qBittorrent bound to one network interface."""
    current = prefs.get("current_network_interface")
    if interface and current != interface:
        logger.info(f"qBittorrent is bound to {current or 'any interface'}, binding it to {interface}")
        qb_api.set_preferences({"current_network_interface": interface})


def setup_logging(log_level: str = "INFO"):
    """Setup logging configuration with loguru."""
    logger.remove()  # Remove default handler
    if log_level == "DEBUG":
        logger.add(
            sys.stdout,
            level=log_level.upper(),
            format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
            colorize=True
        )
    else: 
        logger.add(
            sys.stdout,
            level=log_level.upper(),
            format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
            colorize=True
        )


def main():
    """Main application entry point."""
    # Configuration from environment variables
    QB_HOST = os.getenv("QB_HOST", "http://localhost:8080")
    QB_USERNAME = os.getenv("QB_USERNAME", "admin")
    QB_PASSWORD = os.getenv("QB_PASSWORD", "adminadmin")
    QB_DISABLE_AUTH = os.getenv("QB_DISABLE_AUTH", "false").lower() in ("true", "1", "yes")
    PORT_FILE = os.getenv("PORT_FILE", "/app/port.dat")
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "10"))
    NETWORK_INTERFACE = os.getenv("NETWORK_INTERFACE", "").strip()
    DHT_RECOVERY_SECONDS = int(os.getenv("DHT_RECOVERY_SECONDS", "0"))
    
    setup_logging(log_level=LOG_LEVEL)
    
    logger.info("Starting PIA qBittorrent Port Helper")
    logger.info(f"qBittorrent Host: {QB_HOST}")
    logger.info(f"Authentication: {'Disabled' if QB_DISABLE_AUTH else 'Enabled'}")
    logger.info(f"Port File: {PORT_FILE}")
    
    # Initialize qBittorrent API
    qb_api = QBittorrentAPI(QB_HOST, QB_USERNAME, QB_PASSWORD, disable_auth=QB_DISABLE_AUTH)
    
    # Test connection
    if not qb_api.login():
        logger.error("Failed to connect to qBittorrent. Exiting.")
        sys.exit(1)
    
    # Create port file handler
    port_handler = PortFileHandler(PORT_FILE, qb_api)
    dht_recovery = DhtRecovery(qb_api, PORT_FILE, DHT_RECOVERY_SECONDS) if DHT_RECOVERY_SECONDS > 0 else None

    if NETWORK_INTERFACE:
        prefs = qb_api.get_preferences()
        if prefs:
            bind_interface(qb_api, prefs, NETWORK_INTERFACE)
    
    # Do initial port check and update if file exists
    if os.path.exists(PORT_FILE):
        logger.info("Checking initial port configuration")
        
        # Read the port from file
        try:
            with open(PORT_FILE, 'r') as f:
                file_port_str = f.read().strip()
            
            if file_port_str:
                file_port = int(file_port_str)
                
                # Get current qBittorrent port
                prefs = qb_api.get_preferences()
                if prefs:
                    current_port = prefs.get('listen_port')
                    
                    if current_port == file_port:
                        logger.info(f"Port already correctly set to {file_port}, no update needed")
                        port_handler.last_port = file_port  # Set last_port to avoid duplicate updates
                    else:
                        logger.info(f"Port mismatch: qBittorrent={current_port}, PIA file={file_port}. Updating...")
                        port_handler.update_port()
                else:
                    logger.warning("Could not read current qBittorrent preferences, performing update anyway")
                    port_handler.update_port()
            else:
                logger.warning("Port file is empty")
                
        except (ValueError, FileNotFoundError) as e:
            logger.error(f"Error reading port file during initial check: {e}")
            
    else:
        logger.warning(f"Port file {PORT_FILE} does not exist yet. Waiting for it to be created.")
    
    # Setup file watcher
    observer = Observer()
    observer.schedule(port_handler, path=os.path.dirname(PORT_FILE), recursive=False)
    observer.start()
    
    logger.info("File watcher started. Monitoring for port changes...")
    
    try:
        while True:
            time.sleep(CHECK_INTERVAL)
            
            # Periodic health check - verify we can still connect to qBittorrent
            prefs = qb_api.get_preferences()
            if prefs is None:
                logger.warning("Lost connection to qBittorrent, attempting to reconnect...")
                qb_api.logged_in = False
                if not qb_api.login():
                    logger.error("Failed to reconnect to qBittorrent")
            else:
                logger.debug(f"Current qBittorrent listening port: {prefs.get('listen_port', 'unknown')}")
                bind_interface(qb_api, prefs, NETWORK_INTERFACE)
                port_handler.reconcile(prefs.get("listen_port"))
                if dht_recovery:
                    dht_recovery.check(prefs, time.monotonic())
                
    except KeyboardInterrupt:
        logger.info("Received interrupt signal. Shutting down...")
    finally:
        observer.stop()
        observer.join()
        logger.info("Application stopped")


if __name__ == "__main__":
    main()
