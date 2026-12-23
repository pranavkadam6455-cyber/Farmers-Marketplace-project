#!/usr/bin/env bash
# Ubuntu 22.04/24.04 EC2 setup script for Farmers Market Place.
# Run from the project directory on your EC2 instance:
#   chmod +x deploy/ec2_setup.sh && ./deploy/ec2_setup.sh
set -euo pipefail

APP_DIR="$(pwd)"
APP_USER="$(whoami)"

sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip nginx

python3 -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

sudo tee /etc/systemd/system/farmers-marketplace.service > /dev/null <<EOF
[Unit]
Description=Farmers Market Place (Flask + Gunicorn)
After=network.target

[Service]
User=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/gunicorn app:app --bind 127.0.0.1:8000 --workers 1 --threads 4 --timeout 120
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo tee /etc/nginx/sites-available/farmers-marketplace > /dev/null <<EOF
server {
    listen 80;
    server_name _;
    client_max_body_size 20M;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/farmers-marketplace /etc/nginx/sites-enabled/farmers-marketplace
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now farmers-marketplace
sudo systemctl restart nginx

echo "Done! Check status with: sudo systemctl status farmers-marketplace"
