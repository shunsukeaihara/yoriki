"""個人のConnectorのファイルの操作（design.md §4.9.7）"""

from connector.models import OAuthService

from .base import FilesError, FilesErrorKind, FileService
from .google import GoogleDrive


def file_service(service: str, access_token: str) -> FileService:
    """サービスの操作。Microsoft（OneDrive・SharePoint）は後の段階で足す"""
    if service == OAuthService.GOOGLE:
        return GoogleDrive(access_token)
    raise FilesError(FilesErrorKind.UNSUPPORTED, "This connector's service is not supported yet.")
