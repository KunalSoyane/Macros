# config/README.md
# This directory is mounted READ-ONLY into all containers.
# It contains config.py (the hard-caps module).
# The learner has NO write path to any file in this directory.
#
# To mount this in Docker Compose the docker-compose.yml uses:
#   CONFIG_HOST_PATH=./config  (set in .env)
#
# Contents:
#   (config.py is at the repo root and copied into containers during build)
#   Additional static config files (symbol lists, fee rate tables) go here.
