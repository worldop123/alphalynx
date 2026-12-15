"""Argon2id 密码哈希与不可逆验证码/恢复码摘要工具。"""

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def hash_password(plain_password: str) -> str:
    """使用 Argon2id 对明文密码加盐哈希。"""
    if len(plain_password) < 8:
        raise ValueError("密码长度至少为 8 位")
    return _HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """校验明文密码与 Argon2id 哈希是否匹配。"""
    try:
        return _HASHER.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def needs_password_rehash(password_hash: str) -> bool:
    """检查哈希参数是否需要按最新基线重新哈希升级。"""
    return _HASHER.check_needs_rehash(password_hash)


def hash_one_time_code(raw_code: str, *, pepper: str) -> str:
    """对恢复码或邮箱验证码做 HMAC-SHA256 摘要，避免明文落库/落缓存。"""
    return hmac.new(pepper.encode(), raw_code.strip().encode(), hashlib.sha256).hexdigest()


def verify_one_time_code(raw_code: str, expected_hash: str, *, pepper: str) -> bool:
    """常量时间比对一次性验证码或恢复码。"""
    actual = hash_one_time_code(raw_code, pepper=pepper)
    return hmac.compare_digest(actual, expected_hash)


def generate_numeric_otp(length: int = 6) -> str:
    """生成密码学安全的数字邮箱验证码。"""
    return "".join(str(secrets.randbelow(10)) for _ in range(length))
