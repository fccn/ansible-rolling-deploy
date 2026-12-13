# Ansible Role: Rolling Deploy

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

An Ansible role for implementing zero-downtime rolling deployments across a cluster of nodes. This role enables controlled, sequential node updates by temporarily blocking upstream load balancer connections using iptables, ensuring high availability during deployments.

## Features

- 🔄 **Zero-downtime deployments** - Maintain service availability during updates
- 🎯 **Blue/green deployment support** - Seamless traffic switching between node sets
- 🔒 **Iptables-based traffic control** - Block/unblock load balancer connections
- 🐳 **Docker and non-Docker compatible** - Works with both deployment types
- 🌐 **IPv4 and IPv6 support** - Dual-stack network compatibility
- ⚡ **Sequential deployment control** - Configurable serial execution

## Requirements

- **Ansible**: 2.9 or higher
- **OS**: Linux distribution with iptables support (Ubuntu, Debian, CentOS/RHEL)
- **Privileges**: Root/sudo access for iptables management
- **Network**: Upstream load balancers configured to respect connection blocks

## Installation

Install from Ansible Galaxy:

```bash
ansible-galaxy install fccn.ansible_rolling_deploy
```

Or add to `requirements.yml`:

```yaml
roles:
  - name: fccn.ansible_rolling_deploy
    version: main
```

## Role Variables

### Required Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `rolling_deploy_parent_servers_ipv4` | List of IPv4 addresses or hostnames of load balancers | `['172.24.1.81', '172.24.1.82']` |

### Optional Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `rolling_deploy_starting` | `false` | Set to `true` to block connections, `false` to unblock |
| `rolling_deploy_parent_servers_ipv6` | `[]` | List of IPv6 addresses of load balancers |
| `rolling_deploy_iptables_state` | Auto-calculated | Iptables rule state (`present` or `absent`) |
| `rolling_deploy_chains` | `[FORWARD, INPUT]` | Iptables chains to modify |
| `rolling_deploy_drain_ports` | `[80, 443]` | Local ports to wait to have no client connection after blocking, `[]` to disable |
| `rolling_deploy_drain_timeout` | `300` | Seconds to wait for each port to drain, per IP family, then it warns and continues |
| `rolling_deploy_drain_exclude_hosts` | `[]` | Remote IPs or hostnames whose connections don't count, like monitoring servers |
| `rolling_deploy_drain_active_connection_states` | `[ESTABLISHED, SYN_RECV]` | TCP states counted as a client connection |

See [defaults/main.yml](defaults/main.yml) for complete variable definitions.

## Configuration Examples

### Define Load Balancers Explicitly

```yaml
rolling_deploy_parent_servers_ipv4:
  - 172.24.1.81
  - 172.24.1.82
  - myloadbalancer.priv.fccn.pt
```

### Use Inventory Groups

Define load balancers in your inventory:

```ini
[load_balancers]
lb01-dev.myservice.fccn.pt ansible_host=172.24.1.81
lb02-dev.myservice.fccn.pt ansible_host=172.24.1.82
```

Reference in playbook:

```yaml
rolling_deploy_parent_servers_ipv4: "{{ groups['load_balancers'] | map('extract', hostvars, ['ansible_host']) | list }}"
```

### IPv6 Support

```yaml
rolling_deploy_parent_servers_ipv6:
  - 2001:db8::1
  - 2001:db8::2
```

## Usage

### Basic Pattern

1. **Block traffic** - Stop new connections to the node
2. **Deploy application** - Update services/containers
3. **Unblock traffic** - Re-enable load balancer connections

### Complete Playbook Example

```yaml
- name: Rolling deployment for application servers
  hosts: app_servers
  serial: "{{ serial_number | default(1) }}"  # Deploy one node at a time
  become: true
  gather_facts: true
  
  vars:
    rolling_deploy_parent_servers_ipv4:
      - 172.24.1.81
      - 172.24.1.82

  tasks:
    - name: Block load balancer connections
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: true
      when: groups['app_servers'] | length > 1

    - name: Wait for active connections to drain
      wait_for:
        timeout: 30

    # Your deployment tasks here
    - name: Deploy application
      docker_container:
        name: myapp
        image: myapp:latest
        state: started
        restart: true

    - name: Verify application health
      uri:
        url: http://localhost:8080/health
        status_code: 200
      retries: 10
      delay: 3

    - name: Re-enable load balancer connections
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: false
      when: groups['app_servers'] | length > 1
```

### Minimal Example

```yaml
- name: Simple rolling deployment
  hosts: web_servers
  serial: 1
  become: true
  tasks:
    - name: Start rolling deploy
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: true
        rolling_deploy_parent_servers_ipv4: ['172.24.1.81']

    # ... your deployment tasks ...

    - name: Finish rolling deploy
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: false
        rolling_deploy_parent_servers_ipv4: ['172.24.1.81']
```

## How It Works

1. **Traffic Blocking Phase** (`rolling_deploy_starting: true`)
   - Inserts iptables rules at the top of FORWARD and INPUT chains
   - Drops every packet from the specified load balancers, including the ones of connections already open,
     so their health checks fail and they stop sending traffic to the node
   - Waits until no client connection is left on `rolling_deploy_drain_ports`, up to
     `rolling_deploy_drain_timeout` seconds for each port and IP family, then warns and continues

2. **Deployment Phase**
   - Node is isolated from new traffic
   - Safe to restart services or deploy updates
   - Health checks can be performed in isolation

3. **Traffic Restoration Phase** (`rolling_deploy_starting: false`)
   - Removes iptables blocking rules
   - Node begins accepting new connections
   - Load balancer resumes forwarding traffic

### Iptables Chains Explained

- **FORWARD chain**: Used for Docker containers with bridge networking
- **INPUT chain**: Used for non-containerized applications or host network mode

## Important Considerations

### Serial Deployment

⚠️ **Critical**: Always use `serial: 1` or small numbers to prevent deploying all nodes simultaneously:

```yaml
- name: Deploy servers
  hosts: app_servers
  serial: "{{ serial_number | default(1) }}"
  # ...
```

This ensures at least some nodes remain available during the deployment.

### Connection Draining

When blocking, the role waits until the load balancers have really stopped sending connections to the node:
no connection in `ESTABLISHED` or `SYN_RECV` state is left on the `rolling_deploy_drain_ports`, to any local IPv4
address, and to any IPv6 address too when `rolling_deploy_parent_servers_ipv6` is set. It doesn't fail
when a port doesn't drain within `rolling_deploy_drain_timeout`, a long download or a client the load balancer
keeps sending to the node (source IP persistence) can keep it busy, it warns and continues. It shows how long
each port took to drain. Any other error, like an unknown connection state, fails the play with the node still
blocked: fix it and run again, or run with `rolling_deploy_starting: false` to unblock the node.

The timeout applies to each port, once for IPv4 and once more for IPv6 when `rolling_deploy_parent_servers_ipv6`
is set, one after the other. A node whose ports never drain waits up to `rolling_deploy_drain_timeout` × number
of ports × number of IP families: with the defaults, 2 × 300 seconds = 10 minutes, 20 minutes with IPv6.

Connections from servers that check the node directly, not through the load balancers, never drain: add them
to `rolling_deploy_drain_exclude_hosts`.

### Health Checks

Always verify application health before re-enabling traffic:

```yaml
- name: Verify service is ready
  uri:
    url: http://localhost:{{ app_port }}/health
    status_code: 200
  retries: 10
  delay: 5
```

### Multi-Node Clusters

Only use this role when you have multiple nodes (`when: groups['servers'] | length > 1`), otherwise you'll cause a complete outage.

## Troubleshooting

### Check Iptables Rules

```bash
# View IPv4 rules
sudo iptables -L -n -v

# View IPv6 rules
sudo ip6tables -L -n -v
```

### Manual Rule Cleanup

If deployment fails and rules aren't cleaned up:

```bash
# Remove blocking rules
sudo iptables -D INPUT -s <load_balancer_ip> -j DROP
sudo iptables -D FORWARD -s <load_balancer_ip> -j DROP
```

### Verify Role Execution

Run with verbose output:

```bash
ansible-playbook -i inventory playbook.yml -vv
```

## Dependencies

None.

## License

[GNU General Public License v3.0](LICENSE)

## Author Information

Created and maintained by **Ivo Branco** at [FCCN](https://www.fccn.pt/).

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.

---

**Repository**: [fccn/ansible-rolling-deploy](https://github.com/fccn/ansible-rolling-deploy)


