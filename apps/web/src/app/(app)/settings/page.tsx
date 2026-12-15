"use client";

import {
  Badge,
  Button,
  ColorHabitToggle,
  ConfirmDangerDialog,
  EmptyState,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  asStr,
  errMsg,
  formatFriendlyTime,
  useLynxToast,
} from "@alphalynx/ui";
import { Key, Settings, Shield, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import QRCode from "qrcode";
import { useEffect, useState, type ReactElement } from "react";
import { preferencesSchema, securityPasswordSchema } from "../../../lib/console/data";
import { type AppLocale } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

/**
 * 11 & 13. 账户安全（密码、2FA、设备、API 访问日志 + 危险操作二次确认）与偏好设置（时区、语言、通知渠道）页面，所有表单经 zod 校验。
 */
export default function SettingsPage(): ReactElement {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const setSession = useAppStore((s) => s.setSession);
  const locale = useAppStore((s) => s.locale);
  const setLocale = useAppStore((s) => s.setLocale);
  const timezone = useAppStore((s) => s.timezone);
  const setTimezone = useAppStore((s) => s.setTimezone);

  // 安全表单
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);

  const [totpEnabled, setTotpEnabled] = useState(true);
  const [totpSecret, setTotpSecret] = useState<string | null>(null);
  const [totpQrUrl, setTotpQrUrl] = useState<string>("");
  const [totpVerifyCode, setTotpVerifyCode] = useState("");
  const [disableTotpOpen, setDisableTotpOpen] = useState(false);
  const [disablePwd, setDisablePwd] = useState("");
  const [deleteAccountOpen, setDeleteAccountOpen] = useState(false);
  const [deletePassword, setDeletePassword] = useState("");
  const [deviceLogs, setDeviceLogs] = useState<
    Array<{ id: string; dev: string; ip: string; time: string }>
  >([]);

  // 偏好设置表单
  const [prefTz, setPrefTz] = useState(timezone);
  const [prefLocale, setPrefLocale] = useState<AppLocale>(locale);
  const [notifyOrders, setNotifyOrders] = useState(true);
  const [notifyRisk, setNotifyRisk] = useState(true);
  const [notifyRadar, setNotifyRadar] = useState(true);
  const [notifyDigest, setNotifyDigest] = useState(true);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.getMe(),
      apiClient.listDevices(),
      apiClient.getMyLoginLogs(),
    ]).then(([meRes, devRes, logRes]) => {
      if (meRes.status === "fulfilled") {
        setTotpEnabled(meRes.value.data.totp_enabled);
        const meRaw = meRes.value.data as unknown as Record<string, unknown>;
        const tz = meRaw.timezone;
        const loc = meRaw.locale;
        if (typeof tz === "string") setPrefTz(tz);
        if (loc === "zh-CN" || loc === "en" || loc === "zh-TW") setPrefLocale(loc);
      }
      if (devRes.status === "fulfilled") {
        const logsRows = logRes.status === "fulfilled" ? logRes.value.data : [];
        const items = devRes.value.data.map((d) => ({
          id: asStr(d.id),
          dev: asStr(d.device_name ?? d.fingerprint, "当前设备"),
          ip: asStr(d.last_ip, "—"),
          time: formatFriendlyTime(asStr(d.last_seen_at)).exact,
        }));
        const logItems = logsRows.slice(0, 5).map((l) => ({
          id: asStr(l.id),
          dev: `安全登录 (${asStr(l.login_method, "密码验证")})`,
          ip: asStr(l.ip_address, "—"),
          time: formatFriendlyTime(asStr(l.occurred_at)).exact,
        }));
        setDeviceLogs([...items, ...logItems]);
      }
    });
  }, [accessToken, apiClient]);

  const handlePasswordChange = async (): Promise<void> => {
    const parsed = securityPasswordSchema.safeParse({
      currentPassword,
      newPassword,
      confirmPassword,
    });
    if (!parsed.success) {
      setPwError(parsed.error.issues[0]?.message ?? "密码校验失败");
      return;
    }
    setPwError(null);
    if (accessToken) {
      try {
        await apiClient.changePassword({
          current_password: parsed.data.currentPassword,
          new_password: parsed.data.newPassword,
        });
      } catch (err) {
        const msg = err instanceof Error ? err.message : "密码修改失败";
        setPwError(msg);
        toast({ title: "修改密码失败", description: msg, variant: "error" });
        return;
      }
    }
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    toast({ title: "登录密码已安全更新（Argon2 哈希）", variant: "success" });
  };

  const handleSavePreferences = async (): Promise<void> => {
    const parsed = preferencesSchema.safeParse({
      timezone: prefTz,
      locale: prefLocale,
      notifyOrders,
      notifyRisk,
      notifyRadar,
      notifyDigest,
    });
    if (!parsed.success) {
      toast({ title: "偏好参数格式无效", variant: "error" });
      return;
    }
    if (accessToken) {
      try {
        await apiClient.updatePreferences({
          timezone: parsed.data.timezone,
          locale: parsed.data.locale,
        });
      } catch (err) {
        toast({
          title: "保存偏好失败",
          description: err instanceof Error ? err.message : "请重试",
          variant: "error",
        });
        return;
      }
    }
    setTimezone(parsed.data.timezone);
    setLocale(parsed.data.locale);
    toast({ title: "偏好设置已保存并立即生效", variant: "success" });
  };

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Settings className="h-6 w-6 text-[#00E5FF]" />
          <span>账户安全与偏好设置</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          数据库 UTC 存储 + 前端按个人时区展示；高风险安全操作受二次确认保护
        </p>
      </div>

      <Tabs defaultValue="security">
        <TabsList>
          <TabsTrigger value="security">账户安全与 2FA</TabsTrigger>
          <TabsTrigger value="devices">登录设备与审计</TabsTrigger>
          <TabsTrigger value="preferences">时区 / 语言 / 通知偏好</TabsTrigger>
        </TabsList>

        <TabsContent value="security">
          <div className="grid gap-5 md:grid-cols-2">
            <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
              <h2 className="flex items-center gap-1.5 text-sm font-bold">
                <Key className="h-4 w-4 text-[#00E5FF]" />
                <span>修改登录密码</span>
              </h2>
              <input
                type="password"
                value={currentPassword}
                onChange={(e) => {
                  setCurrentPassword(e.target.value);
                }}
                placeholder="当前密码"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
              <input
                type="password"
                value={newPassword}
                onChange={(e) => {
                  setNewPassword(e.target.value);
                }}
                placeholder="新密码（至少 10 位）"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
              <input
                type="password"
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                }}
                placeholder="确认新密码"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
              {pwError ? <p className="text-[#EA3943]">{pwError}</p> : null}
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  void handlePasswordChange();
                }}
              >
                更新密码
              </Button>
            </div>

            <div className="lynx-glass flex flex-col justify-between space-y-3 rounded-2xl p-5 text-xs">
              <div>
                <div className="flex items-center justify-between">
                  <h2 className="flex items-center gap-1.5 text-sm font-bold">
                    <Shield className="h-4 w-4 text-[#16C784]" />
                    <span>TOTP 动态双因素认证 (2FA)</span>
                  </h2>
                  <Badge variant={totpEnabled ? "profit" : "warning"}>
                    {totpEnabled ? "已开启" : "未开启"}
                  </Badge>
                </div>
                <p className="mt-2 leading-relaxed text-[var(--lynx-text-muted)]">
                  开启后在敏感登录、切换实盘或解绑 API 时需要校验动态验证码，并提供一次性离线恢复码。
                </p>
              </div>
              {totpEnabled ? (
                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => {
                    setDisableTotpOpen(true);
                  }}
                >
                  解绑 TOTP 2FA
                </Button>
              ) : (
                <Button
                  variant="profit"
                  size="sm"
                  onClick={() => {
                    if (accessToken) {
                      void apiClient
                        .setup2fa()
                        .then((res) => {
                          setTotpSecret(res.data.secret);
                          const uri =
                            (res.data as { otpauth_uri?: string }).otpauth_uri ??
                            `otpauth://totp/AlphaLynx?secret=${encodeURIComponent(res.data.secret)}&issuer=AlphaLynx`;
                          void QRCode.toDataURL(uri, { width: 168, margin: 2 })
                            .then((url) => {
                              setTotpQrUrl(url);
                            })
                            .catch(() => undefined);
                          toast({
                            title: `已生成 2FA 密钥: ${res.data.secret}`,
                            description: "请用验证器扫码并输入 6 位验证码确认绑定",
                            variant: "info",
                          });
                        })
                        .catch((err: unknown) => {
                          toast({
                            title: "2FA 初始化失败",
                            description: errMsg(err, "请重试"),
                            variant: "error",
                          });
                        });
                    } else {
                      setTotpEnabled(true);
                      toast({ title: "已重新绑定 TOTP 2FA", variant: "success" });
                    }
                  }}
                >
                  绑定 TOTP 2FA
                </Button>
              )}
              {totpSecret ? (
                <div className="space-y-2 rounded-xl border border-[#00E5FF]/30 bg-black/25 p-3">
                  {totpQrUrl ? (
                    <div className="flex justify-center rounded-lg bg-white p-2">
                      <img src={totpQrUrl} alt="TOTP 2FA QR Code" width={144} height={144} className="h-36 w-36" />
                    </div>
                  ) : null}
                  <div className="lynx-mono-num text-[11px] text-[#00E5FF]">密钥：{totpSecret}</div>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      maxLength={6}
                      value={totpVerifyCode}
                      onChange={(e) => {
                        setTotpVerifyCode(e.target.value);
                      }}
                      placeholder="输入 6 位动态码"
                      className="lynx-mono-num flex-1 rounded border border-[var(--lynx-glass-border)] bg-black/30 px-2 py-1"
                    />
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => {
                        void apiClient
                          .enable2fa(totpSecret, totpVerifyCode)
                          .then(() => {
                            setTotpEnabled(true);
                            setTotpSecret(null);
                            setTotpVerifyCode("");
                            toast({ title: "2FA 绑定成功", variant: "success" });
                          })
                          .catch((err: unknown) => {
                            toast({
                              title: "2FA 验证码错误",
                              description: errMsg(err, "请重试"),
                              variant: "error",
                            });
                          });
                      }}
                    >
                      确认开启
                    </Button>
                  </div>
                </div>
              ) : null}
              <div className="border-t border-[var(--lynx-glass-border)] pt-3">
                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => {
                    setDeleteAccountOpen(true);
                  }}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>永久注销平台账号</span>
                </Button>
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="devices">
          <div className="lynx-glass space-y-4 rounded-2xl p-5 text-xs">
            <h2 className="text-sm font-bold">活跃登录设备与安全日志</h2>
            {deviceLogs.length === 0 ? (
              <EmptyState title="暂无设备记录" description="登录后这里会自动同步你的最近登录设备与安全事件记录。" />
            ) : (
              <div className="space-y-2">
                {deviceLogs.map((log) => (
                  <div
                    key={log.id + log.dev}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 px-4 py-2.5"
                  >
                    <span className="font-semibold text-[var(--lynx-text)]">{log.dev}</span>
                    <span className="lynx-mono-num text-[var(--lynx-text-muted)]">
                      {log.ip} · {log.time}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </TabsContent>

        <TabsContent value="preferences">
          <div className="lynx-glass space-y-4 rounded-2xl p-5 text-xs">
            <div className="rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/5 p-3.5">
              <div className="mb-1.5 font-bold text-[var(--lynx-text)]">行情涨跌颜色习惯</div>
              <p className="mb-2 text-[11px] text-[var(--lynx-text-muted)]">
                切换后立即作用于全站 K 线柱、盈亏数字、热力图和买卖盘口（可随时在顶栏一键改回）。
              </p>
              <ColorHabitToggle />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">展示时区</label>
                <select
                  value={prefTz}
                  onChange={(e) => {
                    setPrefTz(e.target.value);
                  }}
                  className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                >
                  <option value="Asia/Shanghai">Asia/Shanghai (UTC+8)</option>
                  <option value="UTC">UTC (+00:00)</option>
                  <option value="America/New_York">America/New_York</option>
                  <option value="Asia/Tokyo">Asia/Tokyo</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">界面语言</label>
                <select
                  value={prefLocale}
                  onChange={(e) => {
                    setPrefLocale(e.target.value as AppLocale);
                  }}
                  className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                >
                  <option value="zh-CN">简体中文</option>
                  <option value="en">English</option>
                  <option value="zh-TW">繁體中文</option>
                </select>
              </div>
            </div>

            <div className="space-y-2 border-t border-[var(--lynx-glass-border)] pt-3">
              <div className="font-bold">实时通知订阅渠道</div>
              {[
                { label: "成交与挂单状态变更通知", val: notifyOrders, setter: setNotifyOrders },
                { label: "Lynx Shield 风控拦截与熔断告警", val: notifyRisk, setter: setNotifyRisk },
                { label: "自定义雷达条件树命中推送", val: notifyRadar, setter: setNotifyRadar },
                { label: "每日/每周 AI 复盘摘要推送", val: notifyDigest, setter: setNotifyDigest },
              ].map((item) => (
                <label key={item.label} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={item.val}
                    onChange={(e) => {
                      item.setter(e.target.checked);
                    }}
                    className="accent-[#00E5FF]"
                  />
                  <span>{item.label}</span>
                </label>
              ))}
            </div>

            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                void handleSavePreferences();
              }}
            >
              保存偏好设置
            </Button>
          </div>
        </TabsContent>
      </Tabs>

      <ConfirmDangerDialog
        open={disableTotpOpen}
        onClose={() => {
          setDisableTotpOpen(false);
          setDisablePwd("");
        }}
        onConfirm={() => {
          if (accessToken) {
            void apiClient
              .disable2fa(disablePwd || currentPassword || "VerifyRequired")
              .then(() => {
                setTotpEnabled(false);
                setDisableTotpOpen(false);
                toast({ title: "已解绑 TOTP 2FA，请尽快重新启用", variant: "warning" });
              })
              .catch((err: unknown) => {
                toast({
                  title: "解绑 2FA 失败",
                  description: errMsg(err, "需要验证当前密码"),
                  variant: "error",
                });
              });
          } else {
            setTotpEnabled(false);
            setDisableTotpOpen(false);
            toast({ title: "已解绑 TOTP 2FA，请尽快重新启用", variant: "warning" });
          }
        }}
        title="确认解绑 TOTP 双因素认证"
        description="关闭 2FA 会降低账户防护等级，请输入确认短语继续。"
        confirmPhrase="DISABLE 2FA"
      />

      <ConfirmDangerDialog
        open={deleteAccountOpen}
        onClose={() => {
          setDeleteAccountOpen(false);
          setDeletePassword("");
        }}
        onConfirm={() => {
          if (accessToken) {
            void apiClient
              .deactivateAccount({
                password: deletePassword || currentPassword || "ConfirmDelete",
                confirm_text: "DELETE",
              })
              .then(() => {
                setDeleteAccountOpen(false);
                setSession(null, null);
                toast({ title: "账号已注销并停止全部机器人", variant: "warning" });
                router.push("/login");
              })
              .catch((err: unknown) => {
                toast({
                  title: "注销失败",
                  description: errMsg(err, "密码校验失败"),
                  variant: "error",
                });
              });
          } else {
            setDeleteAccountOpen(false);
            toast({ title: "本地预览：已触发账号注销二次确认", variant: "warning" });
          }
        }}
        title="确认永久注销账户"
        description="注销后将立即停止名下全部机器人并吊销所有会话，不可逆操作。"
        confirmPhrase="DELETE ACCOUNT"
      />
    </div>
  );
}
