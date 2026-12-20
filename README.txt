BlazeNodes KVM node
=====================
1. ./setup.sh      (one time; installs dependencies and the base OS image)
2. ./start.sh      (runs the agent, opens a free trycloudflare.com tunnel and registers with your panel)

config.json holds this node's secret token and the panel URL. Keep it private.
If the panel URL in config.json is not reachable from this machine, copy the printed tunnel URL into
Admin > Nodes > Edit on the panel. Keep it running with: nohup ./start.sh > node.log 2>&1 &   (or tmux/screen/systemd)
Quick tunnels get a new URL on every restart; the agent re-registers automatically.
