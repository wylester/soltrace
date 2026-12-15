"""交易解析离线测试。本文件的地址、签名和交易全部为模拟样本。"""

import unittest

from backend.transaction_parser import parse_sol_transfers


WALLET = "mock-wallet"
OTHER = "mock-counterparty"
PAYER = "mock-payer"
SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


def mock_transfer(source=OTHER, destination=WALLET, lamports=250_000_000):
    return {
        "program": "system",
        "programId": SYSTEM_PROGRAM,
        "parsed": {
            "type": "transfer",
            "info": {"source": source, "destination": destination, "lamports": lamports},
        },
    }


def mock_token_instruction(instruction_type):
    return {
        "program": "spl-token",
        "programId": TOKEN_PROGRAM,
        "parsed": {
            "type": instruction_type,
            "info": {
                "source": OTHER,
                "destination": WALLET,
                "tokenAmount": {"amount": "250000000", "decimals": 9},
            },
        },
    }


def mock_transaction(*instructions):
    return {
        "slot": 123,
        "blockTime": 1_790_000_000,
        "meta": {
            "err": None,
            "fee": 5_000,
            "preBalances": [1_000_000, 3_000_000_000, 1_000_000_000, 1],
            "postBalances": [995_000, 3_250_000_000, 750_000_000, 1],
        },
        "transaction": {
            "signatures": ["mock-signature"],
            "message": {
                "accountKeys": [
                    {"pubkey": PAYER, "signer": True, "source": "transaction"},
                    {"pubkey": WALLET, "signer": False, "source": "lookupTable"},
                    {"pubkey": OTHER, "signer": True, "source": "transaction"},
                    {"pubkey": SYSTEM_PROGRAM, "signer": False, "source": "transaction"},
                ],
                "instructions": list(instructions),
            },
        },
    }


class TestTransactionParser(unittest.TestCase):
    def test_incoming_transfer_returns_instruction_and_transaction_fields(self):
        tx = mock_transaction(mock_transfer())

        self.assertEqual(parse_sol_transfers(tx, WALLET), [{
            "signature": "mock-signature",
            "slot": 123,
            "block_time": 1_790_000_000,
            "instruction_index": 0,
            "source": OTHER,
            "destination": WALLET,
            "direction": "in",
            "amount_lamports": 250_000_000,
            "fee_lamports": 5_000,
            "fee_payer": PAYER,
            "wallet_pre_balance_lamports": 3_000_000_000,
            "wallet_post_balance_lamports": 3_250_000_000,
            "wallet_balance_change_lamports": 250_000_000,
        }])

    def test_outgoing_amount_excludes_fee_paid_by_wallet(self):
        tx = mock_transaction(mock_transfer(WALLET, OTHER))
        tx["transaction"]["message"]["accountKeys"] = [WALLET, OTHER, SYSTEM_PROGRAM]
        tx["meta"]["preBalances"] = [3_000_000_000, 1_000_000_000, 1]
        tx["meta"]["postBalances"] = [2_749_995_000, 1_250_000_000, 1]

        event, = parse_sol_transfers(tx, WALLET)
        self.assertEqual(event["direction"], "out")
        self.assertEqual(event["amount_lamports"], 250_000_000)
        self.assertEqual(event["fee_lamports"], 5_000)
        self.assertEqual(event["fee_payer"], WALLET)
        self.assertEqual(event["wallet_balance_change_lamports"], -250_005_000)

    def test_third_party_pays_fee_for_outgoing_transfer(self):
        tx = mock_transaction(mock_transfer(WALLET, OTHER))
        tx["meta"]["postBalances"] = [995_000, 2_750_000_000, 1_250_000_000, 1]

        event, = parse_sol_transfers(tx, WALLET)
        self.assertEqual(event["fee_payer"], PAYER)
        self.assertEqual(event["fee_lamports"], 5_000)
        self.assertEqual(event["wallet_balance_change_lamports"], -250_000_000)

    def test_multiple_native_transfers_are_separate_in_mixed_transaction(self):
        tx = mock_transaction(
            mock_transfer(OTHER, WALLET, 300_000_000),
            mock_token_instruction("transferChecked"),
            mock_transfer(WALLET, OTHER, 50_000_000),
        )

        incoming, outgoing = parse_sol_transfers(tx, WALLET)
        self.assertEqual((incoming["instruction_index"], outgoing["instruction_index"]), (0, 2))
        self.assertEqual((incoming["direction"], outgoing["direction"]), ("in", "out"))
        self.assertEqual((incoming["amount_lamports"], outgoing["amount_lamports"]),
                         (300_000_000, 50_000_000))
        for event in (incoming, outgoing):
            self.assertEqual(event["signature"], "mock-signature")
            self.assertEqual(event["fee_lamports"], 5_000)
            self.assertEqual(event["fee_payer"], PAYER)
            self.assertEqual(event["wallet_balance_change_lamports"], 250_000_000)

    def test_self_transfer_has_own_direction(self):
        tx = mock_transaction(mock_transfer(WALLET, WALLET, 10))
        tx["meta"]["postBalances"] = [995_000, 3_000_000_000, 1_000_000_000, 1]

        event, = parse_sol_transfers(tx, WALLET)
        self.assertEqual(event["direction"], "self")
        self.assertEqual(event["amount_lamports"], 10)
        self.assertEqual(event["wallet_balance_change_lamports"], 0)

    def test_unrelated_transfer_returns_no_events(self):
        tx = mock_transaction(mock_transfer(OTHER, PAYER))
        self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_failed_transaction_returns_no_events(self):
        tx = mock_transaction(mock_transfer())
        tx["meta"]["err"] = {"InstructionError": [0, "InsufficientFunds"]}
        self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_spl_token_transfer_checked_returns_no_events(self):
        tx = mock_transaction(mock_token_instruction("transferChecked"))
        self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_inner_sol_transfer_returns_no_events(self):
        tx = mock_transaction(mock_token_instruction("transferChecked"))
        tx["meta"]["innerInstructions"] = [{"index": 0, "instructions": [mock_transfer()]}]
        self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_token_account_closure_returns_no_events(self):
        close_account = mock_token_instruction("closeAccount")
        close_account["parsed"]["info"] = {
            "account": OTHER,
            "destination": WALLET,
            "owner": WALLET,
        }
        tx = mock_transaction(close_account)
        tx["meta"]["postBalances"] = [995_000, 4_000_000_000, 0, 1]
        self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_balance_change_without_transfer_returns_no_events(self):
        self.assertEqual(parse_sol_transfers(mock_transaction(), WALLET), [])

    def test_same_instruction_name_from_other_program_returns_no_events(self):
        instruction = mock_transfer()
        instruction["programId"] = TOKEN_PROGRAM
        self.assertEqual(parse_sol_transfers(mock_transaction(instruction), WALLET), [])

    def test_missing_auxiliary_fields_return_none(self):
        tx = mock_transaction(mock_transfer())
        del tx["blockTime"]
        del tx["meta"]["fee"]
        del tx["meta"]["preBalances"]
        del tx["meta"]["postBalances"]
        del tx["transaction"]["message"]["accountKeys"]

        event, = parse_sol_transfers(tx, WALLET)
        for field in (
            "block_time", "fee_lamports", "fee_payer", "wallet_pre_balance_lamports",
            "wallet_post_balance_lamports", "wallet_balance_change_lamports",
        ):
            with self.subTest(field=field):
                self.assertIsNone(event[field])

    def test_missing_pre_balance_does_not_hide_post_balance(self):
        tx = mock_transaction(mock_transfer())
        del tx["meta"]["preBalances"]

        event, = parse_sol_transfers(tx, WALLET)
        self.assertIsNone(event["wallet_pre_balance_lamports"])
        self.assertEqual(event["wallet_post_balance_lamports"], 3_250_000_000)
        self.assertIsNone(event["wallet_balance_change_lamports"])

    def test_missing_or_invalid_transaction_input_raises(self):
        for value in (None, [], {}, {"slot": 123, "meta": None}):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_sol_transfers(value, WALLET)
        with self.assertRaisesRegex(ValueError, "wallet_address"):
            parse_sol_transfers(mock_transaction(), "")

    def test_missing_required_fields_raise(self):
        tx = mock_transaction(mock_transfer())
        message = tx["transaction"]["message"]
        for record, field in (
            (tx, "slot"), (tx["meta"], "err"), (tx["transaction"], "signatures"),
            (message, "instructions"), (message["instructions"][0], "programId"),
            (message["instructions"][0]["parsed"]["info"], "lamports"),
        ):
            with self.subTest(field=field):
                value = record.pop(field)
                with self.assertRaisesRegex(ValueError, field):
                    parse_sol_transfers(tx, WALLET)
                record[field] = value

    def test_invalid_transfer_amounts_raise(self):
        for amount in (False, -1, 0.5, "5000", None, 1 << 64):
            with self.subTest(amount=amount):
                tx = mock_transaction(mock_transfer(lamports=amount))
                with self.assertRaisesRegex(ValueError, "lamports"):
                    parse_sol_transfers(tx, WALLET)

    def test_zero_and_large_amounts_are_preserved_as_integers(self):
        for amount in (0, (1 << 64) - 1):
            with self.subTest(amount=amount):
                event, = parse_sol_transfers(mock_transaction(mock_transfer(lamports=amount)), WALLET)
                self.assertIs(type(event["amount_lamports"]), int)
                self.assertEqual(event["amount_lamports"], amount)

    def test_misaligned_balance_list_raises(self):
        tx = mock_transaction(mock_transfer())
        tx["meta"]["postBalances"].pop()
        with self.assertRaisesRegex(ValueError, "postBalances"):
            parse_sol_transfers(tx, WALLET)

    def test_legacy_v0_and_v1_parsed_messages_return_same_transfer(self):
        for version in ("legacy", 0, 1):
            with self.subTest(version=version):
                tx = mock_transaction(mock_transfer())
                tx["version"] = version
                message = tx["transaction"]["message"]
                keys = message["accountKeys"]
                keys[:] = [keys[0], keys[2], keys[3], keys[1]]
                tx["meta"]["preBalances"] = [1_000_000, 1_000_000_000, 1, 3_000_000_000]
                tx["meta"]["postBalances"] = [995_000, 750_000_000, 1, 3_250_000_000]
                if version == 0:
                    message["addressTableLookups"] = [
                        {"accountKey": "mock-table", "writableIndexes": [0], "readonlyIndexes": []}
                    ]
                else:
                    keys[-1]["source"] = "transaction"
                if version == 1:
                    message["transactionConfig"] = {
                        "computeUnitLimit": 30_000,
                        "heapSize": None,
                        "loadedAccountsDataSizeLimit": 200_000,
                        "priorityFee": None,
                    }

                event, = parse_sol_transfers(tx, WALLET)
                self.assertEqual(event["direction"], "in")
                self.assertEqual(event["amount_lamports"], 250_000_000)
                self.assertEqual(event["fee_lamports"], 5_000)
                self.assertEqual(event["fee_payer"], PAYER)
                self.assertEqual(event["wallet_pre_balance_lamports"], 3_000_000_000)
                self.assertEqual(event["wallet_post_balance_lamports"], 3_250_000_000)
                self.assertEqual(event["wallet_balance_change_lamports"], 250_000_000)

    def test_malformed_transaction_error_raises(self):
        for error in ({}, "", False, {"UnknownError": 1}, {"InstructionError": []},
                      {"InstructionError": [False, "InvalidArgument"]},
                      {"InstructionError": [0, {}]},
                      {"InstructionError": [0, {"Custom": -1}]},
                      {"InsufficientFundsForRent": {"account_index": "0"}},
                      {"DuplicateInstruction": 0, "InstructionError": [0, "InvalidArgument"]}):
            with self.subTest(error=error):
                tx = mock_transaction(mock_transfer())
                tx["meta"]["err"] = error
                with self.assertRaisesRegex(ValueError, "meta.err"):
                    parse_sol_transfers(tx, WALLET)

    def test_recognized_transaction_errors_still_return_no_events(self):
        for error in ("BlockhashNotFound", {"InstructionError": [0, {"Custom": 1}]},
                      {"InstructionError": [0, {"BorshIoError": "historical error"}]},
                      {"DuplicateInstruction": 0},
                      {"InsufficientFundsForRent": {"account_index": 1}},
                      {"ProgramExecutionTemporarilyRestricted": {"account_index": 1}}):
            with self.subTest(error=error):
                tx = mock_transaction(mock_transfer())
                tx["meta"]["err"] = error
                self.assertEqual(parse_sol_transfers(tx, WALLET), [])

    def test_incomplete_system_instruction_raises_malformed_error(self):
        for fields in ({}, {"accounts": [OTHER, WALLET]},
                       {"accounts": OTHER, "data": "3Bxs412MvVNQj175"},
                       {"accounts": [None], "data": "3Bxs412MvVNQj175"},
                       {"accounts": [OTHER, WALLET], "data": "not base58"}):
            with self.subTest(fields=fields):
                instruction = {"programId": SYSTEM_PROGRAM, **fields}
                with self.assertRaisesRegex(ValueError, r"instructions\[0\].*格式无效"):
                    parse_sol_transfers(mock_transaction(instruction), WALLET)

    def test_partially_decoded_system_instruction_reports_unsupported(self):
        instruction = {
            "programId": SYSTEM_PROGRAM,
            "accounts": [OTHER, WALLET],
            "data": "3Bxs412MvVNQj175",
            "stackHeight": 1,
        }
        with self.assertRaisesRegex(ValueError, r"instructions\[0\].*部分解码.*不支持"):
            parse_sol_transfers(mock_transaction(instruction), WALLET)

    def test_memo_text_and_partially_decoded_non_system_are_ignored(self):
        memo = {
            "programId": "Memo4c2pN8afCj432Lb7RMVKi9PbQnnW7ewFFaV3oAH",
            "parsed": "test memo",
        }
        unparsed = {"programId": TOKEN_PROGRAM, "accounts": [], "data": "2"}
        tx = mock_transaction(memo, unparsed, mock_transfer())

        event, = parse_sol_transfers(tx, WALLET)
        self.assertEqual(event["instruction_index"], 2)
        self.assertEqual(event["amount_lamports"], 250_000_000)
