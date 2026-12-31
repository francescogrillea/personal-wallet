import logging
import os
from itertools import chain
from socket import gaierror
from time import sleep

import pandas as pd
from google.auth.exceptions import TransportError
from google.oauth2 import service_account
from googleapiclient.discovery import build
from httplib2 import ServerNotFoundError

from model.transaction import TransactionDTO
from model.portfolio import PortfolioMovementDTO, PortfolioSnapshotDTO
from storage.base_storage import BaseStorage, BaseStorageResponse

logger = logging.getLogger(__name__)
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
READ_ATTEMPTS = 3
CONNECTION_ERRORS = (ConnectionError, TimeoutError, gaierror, ServerNotFoundError, TransportError)

class GoogleSheetStorageResponse(BaseStorageResponse):
    ...


def _save_error(operation: str, error: Exception) -> GoogleSheetStorageResponse:
    logger.exception("Google Sheets save failed for %s", operation)
    if isinstance(error, CONNECTION_ERRORS):
        message = "Il server non riesce a contattare Google Sheets. Riprova tra poco."
    else:
        message = str(error)
    return GoogleSheetStorageResponse(status="error", items_saved=0, error_message=message)


class GoogleSheetStorage(BaseStorage):

    def __init__(
        self,
        spreadsheet_id: str,
        table_liquidity_movements: str,
        table_portfolio_movements: str,
        table_portfolio_snapshot: str,
    ):
        self.spreadsheet_id = spreadsheet_id
        self.table_liquidity_movements = table_liquidity_movements
        self.table_portfolio_movements = table_portfolio_movements
        self.table_portfolio_snapshot = table_portfolio_snapshot
        _credentials = self._load_credentials_from_env()
        _auth = service_account.Credentials.from_service_account_info(_credentials, scopes=SCOPES)

        self.service = build('sheets', 'v4', credentials=_auth)

    @staticmethod
    def _load_credentials_from_env(key_prefix="GOOGLE_SHEET_"):
        """
        Format the environment variables with the specified prefix into a dictionary suitable for service account credentials.
        """

        return {
            key.removeprefix(key_prefix).lower(): value
            for key, value in os.environ.items()
            if key.startswith(key_prefix)
        }

    def load_ids(self, table: str) -> set[str]:
        sheet, cell = table.rsplit('!', 1)
        col, row = ''.join(c for c in cell if c.isalpha()), ''.join(c for c in cell if c.isdigit())
        digest_col = chr(ord(col) + 1)  # digest is the 2nd field
        request = self.service.spreadsheets().values().get(
            spreadsheetId=self.spreadsheet_id,
            range=f"{sheet}!{digest_col}{row}:{digest_col}"
        )
        for attempt in range(1, READ_ATTEMPTS + 1):
            try:
                result = request.execute()
                break
            except CONNECTION_ERRORS as error:
                if attempt == READ_ATTEMPTS:
                    raise
                logger.warning(
                    "Google Sheets ID lookup failed on attempt %d/%d (%s); retrying",
                    attempt, READ_ATTEMPTS, type(error).__name__,
                )
                sleep(0.5 * 2 ** (attempt - 1))
        return set(chain.from_iterable(result.get('values', [])))

    
    def convert_liquidity_movements(self, data: list[TransactionDTO]) -> pd.DataFrame:
        
        COLUMNS = ['uid', 'digest', 'upload_datetime', 'value_date', 'accounting_date', 'amount', 'description', 'category']
        df = pd.DataFrame([transaction.model_dump() for transaction in data])[COLUMNS]
        df['value_date'] = df['value_date'].apply(lambda x: x.strftime('%d/%m/%Y'))
        df['accounting_date'] = df['accounting_date'].apply(lambda x: x.strftime('%d/%m/%Y'))
        df['upload_datetime'] = df['upload_datetime'].apply(lambda x: x.strftime('%d/%m/%Y %H.%M.%S'))
        
        return df

    def save_liquidity_movements(self, data: list[TransactionDTO]) -> GoogleSheetStorageResponse:
        try:
            range = self.table_liquidity_movements
            
            existing_digests = self.load_ids(self.table_liquidity_movements)
            data = [t for t in data if t.digest not in existing_digests]

            if not data:
                return GoogleSheetStorageResponse(status="success", items_saved=0)
            
            df = self.convert_liquidity_movements(data=data)
            body = {
                'values': df.values.tolist()
            }

            self.service.spreadsheets().values().append(
                spreadsheetId=self.spreadsheet_id,
                range=range,
                valueInputOption='RAW',
                insertDataOption='INSERT_ROWS',
                body=body
            ).execute()
            return GoogleSheetStorageResponse(status="success", items_saved=len(data))
        except Exception as error:
            return _save_error("liquidity movements", error)

    def convert_portfolio_snapshot(self, data: list[PortfolioSnapshotDTO]) -> pd.DataFrame:
        df = pd.DataFrame([d.model_dump() for d in data])
        df['upload_date'] = df['upload_date'].apply(lambda x: x.strftime('%d/%m/%Y'))
        return df

    def save_portfolio_snapshot(self, data: list[PortfolioSnapshotDTO]) -> GoogleSheetStorageResponse:
        
        try:
            range = self.table_portfolio_snapshot

            df = self.convert_portfolio_snapshot(data=data)
            self.service.spreadsheets().values().append(
                spreadsheetId=self.spreadsheet_id,
                range=range,
                valueInputOption='RAW',
                insertDataOption='INSERT_ROWS',
                body={
                    'values': df.values.tolist()
                }
            ).execute()
            return GoogleSheetStorageResponse(status="success", items_saved=len(df))            
        except Exception as error:
            return _save_error("portfolio snapshot", error)
        
    def convert_portfolio_movements(self, data: list[PortfolioMovementDTO]) -> pd.DataFrame:
        
        COLUMNS = ['uid', 'digest', 'upload_datetime', 'value_date', 'accounting_date', 'title', 'isin', 'movement_type', 'unit_price', 'quantity', 'exchange_rate', 'invested_capital']
        df = pd.DataFrame([d.model_dump() for d in data])[COLUMNS]
        df['value_date'] = df['value_date'].apply(lambda x: x.strftime('%d/%m/%Y'))
        df['accounting_date'] = df['accounting_date'].apply(lambda x: x.strftime('%d/%m/%Y'))
        df['upload_datetime'] = df['upload_datetime'].apply(lambda x: x.strftime('%d/%m/%Y %H.%M.%S'))
        
        return df
    
    def save_portfolio_movements(self, data: list[PortfolioMovementDTO]) -> GoogleSheetStorageResponse:
        range = self.table_portfolio_movements
        try:
            existing_digests = self.load_ids(self.table_portfolio_movements)
            data = [t for t in data if t.digest not in existing_digests]

            if not data:
                return GoogleSheetStorageResponse(status="success", items_saved=0)
        
            df = self.convert_portfolio_movements(data=data)
            body = {
                'values': df.values.tolist()
            }

            self.service.spreadsheets().values().append(
                spreadsheetId=self.spreadsheet_id,
                range=range,
                valueInputOption='RAW',
                insertDataOption='INSERT_ROWS',
                body=body
            ).execute()
            return GoogleSheetStorageResponse(status="success", items_saved=len(data))
        except Exception as error:
            return _save_error("portfolio movements", error)

    def load(self) -> list[TransactionDTO]:
        raise NotImplementedError("Load method is not implemented for GoogleSheetStorage.")
