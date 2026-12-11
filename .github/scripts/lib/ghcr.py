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
"""Read Dioptra image indexes and their platform configurations anonymously."""

import hashlib
from collections.abc import Iterator
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from .constants import (
    DIGEST,
    IMAGE_TYPES,
    INDEX_TYPES,
    LABELS,
    REGISTRY_HOST,
)


class RegistryError(Exception):
    """The requested registry operation could not be completed."""


def digest_of(content: bytes) -> str:
    """Compute the SHA-256 digest used in a registry reference.

    Args:
        content: Original bytes of a manifest or blob.

    Returns:
        The lowercase hexadecimal digest with its ``sha256:`` prefix.
    """
    return "sha256:" + hashlib.sha256(content).hexdigest()


def json_object(response: httpx.Response) -> dict[str, Any]:
    """Read a JSON object from a registry response.

    Args:
        response: HTTP response containing the registry document.

    Returns:
        The decoded object with its original field names.

    Raises:
        RegistryError: The body is invalid JSON or contains a different JSON type.
    """
    try:
        value = response.json()
    except ValueError as error:
        raise RegistryError(f"Invalid JSON at {response.request.url.path}") from error
    return _object(value, response.request.url.path)


def _object(value: object, location: str) -> dict[str, Any]:
    """Require a JSON object where the registry format calls for named fields.

    Args:
        value: Decoded JSON value to check.
        location: Resource or field to identify in an error message.

    Returns:
        The supplied dictionary.

    Raises:
        RegistryError: The value is not a JSON object.
    """
    if not isinstance(value, dict):
        raise RegistryError(f"Expected a JSON object for {location}")
    return value


class Repository:
    """Read the tags, image indexes and platform configurations for one service.

    Attributes:
        client: HTTP client shared with the caller, who owns its lifetime.
        name: Repository path within GHCR, such as ``example-owner/dioptra/restapi``.
        image: Repository name including the registry host.
        base_url: Registry API URL for this repository.
        pull_token: Anonymous credential for reading this repository.
    """

    def __init__(self, client: httpx.Client, owner: str, service: str) -> None:
        """Initialize a Repository object.

        Args:
            client: HTTP client configured to follow registry download redirects.
            owner: GitHub login that owns the GHCR repository.
            service: Dioptra service name, such as ``restapi``.
        """
        self.client = client
        self.name = f"{owner.lower()}/dioptra/{service}"
        self.image = f"{REGISTRY_HOST}/{self.name}"
        self.base_url = f"https://{REGISTRY_HOST}/v2/{self.name}"
        self._pull_token: str | None = None

    @property
    def pull_token(self) -> str:
        """Get an anonymous pull token for this service.

        The repository reuses the token until GHCR rejects it.

        Returns:
            The bearer token for read requests to the repository.

        Raises:
            httpx.HTTPError: The token request fails.
            RegistryError: GHCR returns an invalid response or omits the token.
        """
        return self._get_pull_token(None)

    def _get_pull_token(self, deadline: float | None) -> str:
        """Reuse or obtain the repository's anonymous pull token.

        Args:
            deadline: Monotonic deadline shared with the tag read. None uses
                the client's usual timeout.

        Returns:
            The cached token or the new token saved for later requests.

        Raises:
            httpx.HTTPError: The token request fails.
            RegistryError: The response is malformed or has no usable token.
            TimeoutError: The deadline expires before the token request starts.
        """
        if self._pull_token is not None:
            return self._pull_token
        response = self.client.get(
            f"https://{REGISTRY_HOST}/token",
            params={"scope": f"repository:{self.name}:pull", "service": REGISTRY_HOST},
            timeout=self._request_timeout(deadline),
        )
        response.raise_for_status()
        token = json_object(response).get("token")
        if not isinstance(token, str) or not token:
            raise RegistryError(f"Missing anonymous pull token for {self.name}")
        self._pull_token = token
        return token

    def _request_timeout(self, deadline: float | None) -> httpx.Timeout:
        """Calculate the network timeouts for one registry request.

        Args:
            deadline: Monotonic deadline shared by the readback requests.
                None uses the client's configured timeouts.

        Returns:
            The client's timeouts, limited by the remaining time if a deadline
            was supplied.

        Raises:
            TimeoutError: The deadline has already expired.
        """
        timeout = self.client.timeout
        if deadline is None:
            return timeout
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Registry readback deadline expired")

        def cap(value: float | None) -> float:
            return remaining if value is None else min(value, remaining)

        return httpx.Timeout(
            connect=cap(timeout.connect),
            read=cap(timeout.read),
            write=cap(timeout.write),
            pool=cap(timeout.pool),
        )

    def _get(
        self, url: str, accept: str, *, deadline: float | None = None
    ) -> httpx.Response:
        """Read a resource with the repository's pull token.

        Long listings may outlast a token. A single retry on an authentication
        failure lets the read continue with a fresh token. Token renewal shares
        the read's deadline so it cannot restart the polling budget.

        Args:
            url: URL of a resource in this repository's registry API.
            accept: Media types the caller accepts in the response.
            deadline: Monotonic deadline for tag readback. None uses the
                client's usual timeouts.

        Returns:
            The successful HTTP response.

        Raises:
            httpx.HTTPError: The token or resource request fails.
            RegistryError: GHCR does not supply a usable token.
            TimeoutError: The deadline expires before starting a request.
        """
        headers = {
            "Authorization": f"Bearer {self._get_pull_token(deadline)}",
            "Accept": accept,
        }
        response = self.client.get(
            url, headers=headers, timeout=self._request_timeout(deadline)
        )
        # A version with many builds can outlive its initial pull token.
        if response.status_code == 401:
            self._pull_token = None
            headers["Authorization"] = f"Bearer {self._get_pull_token(deadline)}"
            response = self.client.get(
                url, headers=headers, timeout=self._request_timeout(deadline)
            )
        response.raise_for_status()
        return response

    def tags(self) -> Iterator[str]:
        """List the repository's tags across all pages.

        Yields:
            Each tag name as supplied by GHCR, including aliases and build tags.

        Raises:
            httpx.HTTPError: A token or tag listing request fails.
            RegistryError: The token, tag list or pagination link is invalid,
                or a link repeats a previously visited page.
        """
        endpoint = f"{self.base_url}/tags/list"
        url = f"{endpoint}?n=1000"
        visited = set()
        while url:
            if url in visited:
                raise RegistryError(f"Repeated tag listing page for {self.name}")
            visited.add(url)
            response = self._get(url, "application/json")
            tags = json_object(response).get("tags")
            if not isinstance(tags, list) or not all(
                isinstance(tag, str) for tag in tags
            ):
                raise RegistryError(f"Invalid tag listing for {self.name}")
            yield from tags
            url = _next_page(response, endpoint)

    def index(
        self, reference: str, *, deadline: float | None = None
    ) -> tuple[str, dict[str, Any]]:
        """Read an image index by tag or digest.

        Args:
            reference: An image tag or a full SHA-256 digest in this repository.
            deadline: Monotonic deadline for tag readback. None uses the
                client's usual timeouts.

        Returns:
            The digest of the original response bytes and the decoded index.
            Both OCI image indexes and Docker manifest lists are supported.

        Raises:
            httpx.HTTPError: The index or its pull token cannot be retrieved.
            RegistryError: The response is invalid, contains a different type
                of manifest, or disagrees with the requested or reported digest.
            TimeoutError: The deadline expires before starting a request.
        """
        response = self._get(
            f"{self.base_url}/manifests/{reference}",
            ", ".join(INDEX_TYPES),
            deadline=deadline,
        )
        index = json_object(response)
        # OCI permits the document to omit mediaType when conveyed by HTTP.
        media_type = index.get(
            "mediaType", response.headers.get("Content-Type", "").partition(";")[0]
        )
        if media_type not in INDEX_TYPES or not isinstance(
            index.get("manifests"), list
        ):
            raise RegistryError(f"{self.image} {reference} is not an image index")
        digest = digest_of(response.content)
        expected = response.headers.get("Docker-Content-Digest", digest)
        if digest != expected or (DIGEST.fullmatch(reference) and digest != reference):
            raise RegistryError(f"Index digest mismatch for {self.image} {reference}")
        return digest, index

    def existing_digest(self, tag: str, *, deadline: float | None = None) -> str | None:
        """Find the index currently identified by a tag.

        Args:
            tag: Destination tag to inspect.
            deadline: Monotonic deadline for tag readback. None uses the
                client's usual timeouts.

        Returns:
            The index digest, or ``None`` if GHCR reports an unknown manifest.

        Raises:
            httpx.HTTPError: The request fails for any other reason.
            RegistryError: The registry response is malformed or the index
                fails the digest check.
            TimeoutError: The deadline expires before starting a request.
        """
        try:
            digest, _ = self.index(tag, deadline=deadline)
        except httpx.HTTPStatusError as error:
            if _manifest_unknown(error.response):
                return None
            raise
        return digest

    def _document(self, collection: str, digest: str, accept: str) -> dict[str, Any]:
        """Read a manifest or configuration blob by its recorded digest.

        Args:
            collection: Registry API collection, either ``manifests`` or ``blobs``.
            digest: SHA-256 digest from the referring index or manifest.
            accept: Media types the caller accepts.

        Returns:
            The decoded document whose bytes match the digest.

        Raises:
            httpx.HTTPError: A registry request fails.
            RegistryError: The digest, token or document is invalid, or the
                downloaded bytes have a different digest.
        """
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise RegistryError(f"Invalid {collection} digest in {self.name}")
        response = self._get(f"{self.base_url}/{collection}/{digest}", accept)
        if digest_of(response.content) != digest:
            raise RegistryError(
                f"{self.name} {collection} content differs from {digest}"
            )
        return json_object(response)

    def platform_labels(self, descriptor: dict[str, Any]) -> dict[str, Any]:
        """Read the release labels for one platform image.

        Args:
            descriptor: Image index entry that identifies a platform's manifest.

        Returns:
            A dictionary with the platform and its revision, creation time and
            version labels. If the entry omits the platform, the image
            configuration supplies it.

        Raises:
            httpx.HTTPError: A registry request fails.
            RegistryError: The manifest type is unsupported, a digest check
                fails, or the configuration or required labels are invalid.
            KeyError: A descriptor or configuration lacks a required field.
        """
        if descriptor.get("mediaType") not in IMAGE_TYPES:
            raise RegistryError(f"Unsupported platform manifest in {self.name}")
        manifest = self._document(
            "manifests", descriptor["digest"], ", ".join(IMAGE_TYPES)
        )
        image = f"{self.image}@{descriptor['digest']}"
        config_descriptor = _object(
            manifest.get("config"), f"config descriptor of {image}"
        )
        config = self._document(
            "blobs", config_descriptor["digest"], "application/octet-stream"
        )
        settings = _object(config.get("config"), f"configuration of {image}")
        labels = _object(settings.get("Labels"), f"labels of {image}")
        selected = {}
        for name in LABELS:
            value = labels.get(name)
            if not isinstance(value, str) or not value:
                raise RegistryError(
                    f"Missing {name} label on {self.name} {descriptor['digest']}"
                )
            selected[name] = value
        platform = descriptor.get("platform")
        if platform is None:
            platform = {"os": config["os"], "architecture": config["architecture"]}
            if "variant" in config:
                platform["variant"] = config["variant"]
        return {
            "platform": _object(platform, f"platform of {image}"),
            "labels": selected,
        }

    def labels(self, reference: str) -> dict[str, Any]:
        """Read the release labels for each platform in an index.

        BuildKit attestations describe how an image was built and have no
        platform release labels of their own.

        Args:
            reference: Tag or digest of the service image index.

        Returns:
            The index digest and a list of platform and label dictionaries.
            Each platform retains its own creation time.

        Raises:
            httpx.HTTPError: A registry request fails.
            RegistryError: The index has no platform images, or an index,
                manifest, configuration or required label fails validation.
            KeyError: An image descriptor or configuration lacks a required field.
        """
        digest, index = self.index(reference)
        platforms = []
        for entry in index["manifests"]:
            descriptor = _object(entry, f"manifest descriptor of {self.image}@{digest}")
            annotations = _object(
                descriptor.get("annotations", {}), "manifest annotations"
            )
            kind = annotations.get("vnd.docker.reference.type")
            if kind != "attestation-manifest":
                platforms.append(self.platform_labels(descriptor))
        if not platforms:
            raise RegistryError(f"No platform images in {self.image}@{digest}")
        return {"digest": digest, "platforms": platforms}


def _manifest_unknown(response: httpx.Response) -> bool:
    """Check whether GHCR explicitly reports an unknown manifest.

    Args:
        response: The registry's unsuccessful response to an index request.

    Returns:
        True if an HTTP 404 contains only unknown-manifest errors.

    Raises:
        RegistryError: The HTTP 404 body cannot be read as a JSON object.
    """
    if response.status_code != 404:
        return False
    errors = json_object(response).get("errors")
    if not isinstance(errors, list) or not errors:
        return False
    return all(
        isinstance(detail, dict) and detail.get("code") == "MANIFEST_UNKNOWN"
        for detail in errors
    )


def _next_page(response: httpx.Response, endpoint: str) -> str:
    """Find the next page of a repository's tag listing.

    The link must point to the same listing because the next request
    will carry the repository's pull token.

    Args:
        response: Current page of tag results from GHCR.
        endpoint: Full URL of this repository's tag listing without a query.

    Returns:
        The absolute URL of the next page, or an empty string on the last page.

    Raises:
        RegistryError: A pagination link is malformed or its destination
            is outside the requested listing.
    """
    if "link" not in response.headers:
        return ""
    links = response.links
    if not links or any("rel" not in link for link in links.values()):
        raise RegistryError(f"Invalid tag pagination link for {endpoint}")
    link = links.get("next")
    if link is None:
        return ""
    if not link.get("url"):
        raise RegistryError(f"Missing next-page URL for {endpoint}")
    url = urljoin(str(response.url), link["url"])
    # Each continuation must stay on the same authenticated tags/list endpoint.
    if urlsplit(url)._replace(query="", fragment="").geturl() != endpoint:
        raise RegistryError(f"Unexpected tag pagination URL for {endpoint}")
    return url
