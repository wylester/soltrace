"""从 Solana jsonParsed 交易详情中提取顶层原生 SOL 转账。"""

SYSTEM_PROGRAM_ID = "11111111111111111111111111111111"
MAX_LAMPORTS = (1 << 64) - 1


# Solana TransactionError 中无需附带数据的变体。
_TRANSACTION_ERROR_NAMES = frozenset("""
    AccountInUse AccountLoadedTwice AccountNotFound ProgramAccountNotFound
    InsufficientFundsForFee InvalidAccountForFee AlreadyProcessed BlockhashNotFound
    CallChainTooDeep MissingSignatureForFee InvalidAccountIndex SignatureFailure
    InvalidProgramForExecution SanitizeFailure ClusterMaintenance AccountBorrowOutstanding
    WouldExceedMaxBlockCostLimit UnsupportedVersion InvalidWritableAccount
    WouldExceedMaxAccountCostLimit WouldExceedAccountDataBlockLimit TooManyAccountLocks
    AddressLookupTableNotFound InvalidAddressLookupTableOwner InvalidAddressLookupTableData
    InvalidAddressLookupTableIndex InvalidRentPayingAccount WouldExceedMaxVoteCostLimit
    WouldExceedAccountDataTotalLimit MaxLoadedAccountsDataSizeExceeded
    InvalidLoadedAccountsDataSizeLimit ResanitizationNeeded UnbalancedTransaction
    ProgramCacheHitMaxLimit CommitCancelled BailOut
""".split())
_BASE58_ALPHABET = frozenset("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def _require_type(value, expected_type, field):
    if type(value) is not expected_type:
        raise ValueError(f"{field} 缺失或类型无效，应为 {expected_type.__name__}")
    return value


def _require_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 缺失或不是非空字符串")
    return value


def _require_lamports(value, field):
    if type(value) is not int or not 0 <= value <= MAX_LAMPORTS:
        raise ValueError(f"{field} 缺失或不是有效的整数 lamports")
    return value


def _wallet_balance(balances, account_keys, wallet_index, field):
    if balances is None:
        return None

    _require_type(balances, list, field)
    if account_keys is not None and len(balances) != len(account_keys):
        raise ValueError(f"{field} 的条数与 accountKeys 不一致")
    for balance in balances:
        _require_lamports(balance, field)
    return None if wallet_index is None else balances[wallet_index]


def _unsigned_int(value, bits):
    return type(value) is int and 0 <= value < 1 << bits


def _valid_instruction_error(error):
    if isinstance(error, str):
        # 指令错误名称由节点提供。带数据的 Custom 必须使用对象形式。
        return error.isascii() and error.isalnum() and error[0].isupper() and error != "Custom"
    if isinstance(error, dict) and len(error) == 1:
        name, detail = next(iter(error.items()))
        if name == "Custom":
            return _unsigned_int(detail, 32)
        # 旧版节点曾将 BorshIoError 序列化为带消息的对象。
        return name == "BorshIoError" and isinstance(detail, str)
    return False


def _valid_transaction_error(error):
    if isinstance(error, str):
        return error in _TRANSACTION_ERROR_NAMES
    if not isinstance(error, dict) or len(error) != 1:
        return False

    name, detail = next(iter(error.items()))
    if name == "InstructionError":
        return (
            isinstance(detail, list)
            and len(detail) == 2
            and _unsigned_int(detail[0], 8)
            and _valid_instruction_error(detail[1])
        )
    if name == "DuplicateInstruction":
        return _unsigned_int(detail, 8)
    if name in ("InsufficientFundsForRent", "ProgramExecutionTemporarilyRestricted"):
        return (
            isinstance(detail, dict)
            and detail.keys() == {"account_index"}
            and _unsigned_int(detail["account_index"], 8)
        )
    return False


def _report_unparsed_system_instruction(instruction, field):
    accounts = instruction.get("accounts")
    data = instruction.get("data")
    if (
        not isinstance(accounts, list)
        or any(not isinstance(account, str) or not account.strip() for account in accounts)
        or not isinstance(data, str)
        or not data
        or not _BASE58_ALPHABET.issuperset(data)
    ):
        raise ValueError(f"{field} System Program 指令格式无效，缺少 parsed 或有效的 accounts 和 data")
    raise ValueError(f"{field} 是部分解码的 System Program 指令，暂不支持识别其操作")


def parse_sol_transfers(transaction, wallet_address):
    """接收交易详情和钱包地址，按顶层指令顺序返回原生 SOL 转账事件。

    有效的失败交易或无匹配指令时返回空列表，输入无效或遇到部分解码的顶层系统指令时抛出 ValueError。
    fee 和钱包余额字段描述整笔交易，多个事件上的这些字段可能重复。
    """
    _require_text(wallet_address, "wallet_address")
    _require_type(transaction, dict, "交易详情")
    slot = _require_type(transaction.get("slot"), int, "slot")
    if slot < 0:
        raise ValueError("slot 不能为负数")

    meta = _require_type(transaction.get("meta"), dict, "meta")
    if "err" not in meta:
        raise ValueError("meta.err 缺失，无法判断交易执行状态")
    error = meta["err"]
    if error is not None and not _valid_transaction_error(error):
        raise ValueError("meta.err 格式无效或错误类型未知")

    body = _require_type(transaction.get("transaction"), dict, "transaction")
    signatures = _require_type(body.get("signatures"), list, "transaction.signatures")
    if not signatures:
        raise ValueError("transaction.signatures 为空")
    signature = _require_text(signatures[0], "transaction.signatures[0]")
    message = _require_type(body.get("message"), dict, "transaction.message")
    instructions = _require_type(message.get("instructions"), list, "instructions")
    if error is not None:
        return []

    block_time = transaction.get("blockTime")
    if block_time is not None:
        _require_type(block_time, int, "blockTime")
    fee = meta.get("fee")
    if fee is not None:
        _require_lamports(fee, "meta.fee")

    account_keys = message.get("accountKeys")
    addresses = []
    if account_keys is not None:
        _require_type(account_keys, list, "accountKeys")
        for key in account_keys:
            address = key.get("pubkey") if isinstance(key, dict) else key
            addresses.append(_require_text(address, "accountKeys 中的公钥"))
    wallet_index = addresses.index(wallet_address) if wallet_address in addresses else None
    pre_balance = _wallet_balance(meta.get("preBalances"), account_keys, wallet_index, "preBalances")
    post_balance = _wallet_balance(meta.get("postBalances"), account_keys, wallet_index, "postBalances")
    balance_change = None
    if pre_balance is not None and post_balance is not None:
        balance_change = post_balance - pre_balance

    context = {
        "signature": signature,
        "slot": slot,
        "block_time": block_time,
        "fee_lamports": fee,
        "fee_payer": addresses[0] if addresses else None,
        "wallet_pre_balance_lamports": pre_balance,
        "wallet_post_balance_lamports": post_balance,
        "wallet_balance_change_lamports": balance_change,
    }
    events = []
    for index, instruction in enumerate(instructions):
        field = f"instructions[{index}]"
        _require_type(instruction, dict, field)
        program_id = _require_text(instruction.get("programId"), f"{field}.programId")
        if program_id != SYSTEM_PROGRAM_ID:
            continue
        if "parsed" not in instruction:
            _report_unparsed_system_instruction(instruction, field)
        parsed = _require_type(instruction["parsed"], dict, f"{field}.parsed")
        if _require_text(parsed.get("type"), f"{field}.parsed.type") != "transfer":
            continue

        info = _require_type(parsed.get("info"), dict, f"{field}.parsed.info")
        source = _require_text(info.get("source"), f"{field}.parsed.info.source")
        destination = _require_text(info.get("destination"), f"{field}.parsed.info.destination")
        amount = _require_lamports(info.get("lamports"), f"{field}.parsed.info.lamports")
        if source == destination == wallet_address:
            direction = "self"
        elif source == wallet_address:
            direction = "out"
        elif destination == wallet_address:
            direction = "in"
        else:
            continue

        events.append({
            **context,
            "instruction_index": index,
            "source": source,
            "destination": destination,
            "direction": direction,
            "amount_lamports": amount,
        })

    return events
