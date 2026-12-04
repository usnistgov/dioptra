# This Software (Dioptra) is being made available as a public service by the
# National Institute of Standards and Technology (NIST), an Agency of the United
# States Department of Commerce. This software was developed in part by employees of
# NIST and in part by NIST contractors. Copyright in portions of this software that
# were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
# to Title 17 United States Code Section 105, works of NIST employees are not
# subject to copyright protection in the United States. However, NIST may hold
# international copyright in software created by its employees and domestic
# copyright (or licensing rights) in portions of software that were assigned or
# licensed to NIST. To the extent that NIST holds copyright in this software, it is
# being made available under the Creative Commons Attribution 4.0 International
# license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
# of the software developed or licensed by NIST.
#
# ACCESS THE FULL CC BY 4.0 LICENSE HERE:
# https://creativecommons.org/licenses/by/4.0/legalcode
"""Names and formats used to identify Dioptra container builds on GHCR."""

import re

# GHCR repositories and API endpoints
REGISTRY_HOST = "ghcr.io"
REPOSITORY_PREFIX = "usnistgov/dioptra"

SERVICES = (
    "nginx",
    "mlflow-tracking",
    "restapi",
    "pytorch-cpu",
    "tensorflow2-cpu",
    "pytorch-gpu",
    "tensorflow2-gpu",
)

# Package versions, numbered build tags and OCI references
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:dev[0-9]+)?"
BUILD_TAG = re.compile(rf"(?P<version>{VERSION})-build(?P<number>[1-9][0-9]*)")
TAG = re.compile(r"[\w][\w.-]{0,127}", re.ASCII)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# Supported OCI and Docker manifest formats
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
IMAGE_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)

# Required OCI image configuration labels
LABELS = tuple(
    f"org.opencontainers.image.{name}" for name in ("revision", "created", "version")
)
