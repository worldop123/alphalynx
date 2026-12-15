"use client";

import { Badge, Button } from "@alphalynx/ui";
import { FileText, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";

interface AnnouncementItem {
  id: string;
  title: string;
  level?: string;
  content?: string;
  date: string;
  pinned: boolean;
}

interface FaqItem {
  id: string;
  question: string;
  answer: string;
}

/**
 * 9. 内容管理 CMS：平台公告（增删置顶/级别/内容）、官网落地页可配置标题与统计数字、FAQ 问答库、法律文本版本管理。
 */
export default function AdminContentCmsPage(): ReactElement {
  const { executeAuditedAction, apiClient, isAuthenticated } = useAdminContext();

  const [bannerText, setBannerText] = useState("AlphaLynx · 灵犀 1.0 全实时量化控制台已上线");
  const [heroTitle, setHeroTitle] = useState("洞见先机，纪律执行");
  const [heroSubtitle, setHeroSubtitle] = useState(
    "AI 多专家智囊团 + 全市场机会雷达 + Lynx Shield 硬核风控一票否决"
  );
  const [statPairsValue, setStatPairsValue] = useState("5,000+");
  const [pushLatency, setPushLatency] = useState("< 500ms");
  const [exchangesConnected, setExchangesConnected] = useState("OKX / Binance + 7 CCXT");
  const [announcementTitle, setAnnouncementTitle] = useState("");
  const [announcementLevel, setAnnouncementLevel] = useState<"info" | "warning" | "maintenance">("info");
  const [announcementBody, setAnnouncementBody] = useState("");
  const [announcements, setAnnouncements] = useState<AnnouncementItem[]>([
    { id: "ann-1", title: "OKX 统一账户期权希腊值数据接入升级完成", level: "info", date: "2026-12-13", pinned: true },
  ]);
  const [faqs, setFaqs] = useState<FaqItem[]>([]);
  const [newFaqQ, setNewFaqQ] = useState("");
  const [newFaqA, setNewFaqA] = useState("");
  const [legalVersions, setLegalVersions] = useState([
    { key: "terms", doc: "用户服务协议 (/legal/terms)", version: "v2026.1", updatedAt: "2026-12-01" },
    { key: "privacy", doc: "隐私保护政策 (/legal/privacy)", version: "v2026.1", updatedAt: "2026-12-01" },
    { key: "risk_disclosure", doc: "数字资产量化风险告知书 (/legal/risk)", version: "v2026.1", updatedAt: "2026-12-01" },
  ]);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void apiClient.adminGetContent().then((res) => {
      const d = res.data as {
        announcements?: Array<{ id?: string; title?: string; level?: string; content?: string; date?: string; pinned?: boolean }>;
        landing_stats?: {
          covered_pairs?: string;
          banner_text?: string;
          hero_title?: string;
          hero_subtitle?: string;
          push_latency_p95?: string;
          exchanges_connected?: string;
        };
        legal_versions?: { terms?: string; privacy?: string; risk_disclosure?: string };
        faqs?: Array<{ id?: string; question?: string; answer?: string }>;
      };
      if (d.landing_stats?.covered_pairs) setStatPairsValue(d.landing_stats.covered_pairs);
      if (d.landing_stats?.banner_text) setBannerText(d.landing_stats.banner_text);
      if (d.landing_stats?.hero_title) setHeroTitle(d.landing_stats.hero_title);
      if (d.landing_stats?.hero_subtitle) setHeroSubtitle(d.landing_stats.hero_subtitle);
      if (d.landing_stats?.push_latency_p95) setPushLatency(d.landing_stats.push_latency_p95);
      if (d.landing_stats?.exchanges_connected) setExchangesConnected(d.landing_stats.exchanges_connected);
      if (Array.isArray(d.announcements)) {
        setAnnouncements(
          d.announcements.map((a, idx) => ({
            id: a.id ?? `ann-${String(idx)}`,
            title: a.title ?? "",
            level: a.level ?? "info",
            content: a.content ?? "",
            date: a.date ?? "实时",
            pinned: Boolean(a.pinned),
          }))
        );
      }
      if (Array.isArray(d.faqs)) {
        setFaqs(
          d.faqs.map((f, idx) => ({
            id: f.id ?? `faq-${String(idx)}`,
            question: f.question ?? "",
            answer: f.answer ?? "",
          }))
        );
      }
      if (d.legal_versions) {
        setLegalVersions([
          { key: "terms", doc: "用户服务协议 (/legal/terms)", version: d.legal_versions.terms ?? "v1.0", updatedAt: "同步" },
          { key: "privacy", doc: "隐私保护政策 (/legal/privacy)", version: d.legal_versions.privacy ?? "v1.0", updatedAt: "同步" },
          { key: "risk_disclosure", doc: "数字资产量化风险告知书 (/legal/risk)", version: d.legal_versions.risk_disclosure ?? "v1.0", updatedAt: "同步" },
        ]);
      }
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated]);

  const buildPayload = (
    nextAnnouncements: AnnouncementItem[] = announcements,
    nextLegal = legalVersions,
    nextFaqs: FaqItem[] = faqs
  ) => ({
    announcements: nextAnnouncements,
    landing_stats: {
      covered_pairs: statPairsValue,
      banner_text: bannerText,
      hero_title: heroTitle,
      hero_subtitle: heroSubtitle,
      push_latency_p95: pushLatency,
      exchanges_connected: exchangesConnected,
    },
    legal_versions: {
      terms: nextLegal[0]?.version ?? "v1.0",
      privacy: nextLegal[1]?.version ?? "v1.0",
      risk_disclosure: nextLegal[2]?.version ?? "v1.0",
    },
    faqs: nextFaqs,
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <FileText className="h-6 w-6 text-[#00E5FF]" />
          <span>内容管理 CMS（公告 / 官网区块 / 法律版本）</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          管理官网落地页可配置统计指标、系统公告增删置顶与法律合规条款版本号
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        {/* 落地页可配置区块 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">官网落地页可配置区块（主标题 / Banner / 统计条）</h2>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">官网主标题 (Hero Title)</label>
            <input
              type="text"
              value={heroTitle}
              onChange={(e) => {
                setHeroTitle(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">官网副标题 (Hero Subtitle)</label>
            <input
              type="text"
              value={heroSubtitle}
              onChange={(e) => {
                setHeroSubtitle(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">官网顶部 Banner 文案</label>
            <input
              type="text"
              value={bannerText}
              onChange={(e) => {
                setBannerText(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div className="grid grid-cols-3 gap-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">实时监控交易对</label>
              <input
                type="text"
                value={statPairsValue}
                onChange={(e) => {
                  setStatPairsValue(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">P95 推送延迟</label>
              <input
                type="text"
                value={pushLatency}
                onChange={(e) => {
                  setPushLatency(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">接入交易所文案</label>
              <input
                type="text"
                value={exchangesConnected}
                onChange={(e) => {
                  setExchangesConnected(e.target.value);
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
          </div>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              executeAuditedAction({
                action: "cms.landing_blocks.update",
                target: "marketing_home",
                before: {},
                after: { bannerText, heroTitle, statPairsValue, pushLatency },
                onExecute: () => undefined,
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateContent(buildPayload(), totpCode);
                },
              });
            }}
          >
            发布落地页配置更新
          </Button>
        </div>

        {/* 公告发布与删除 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">平台公告管理</h2>
          <div className="grid grid-cols-3 gap-2">
            <input
              type="text"
              value={announcementTitle}
              onChange={(e) => {
                setAnnouncementTitle(e.target.value);
              }}
              placeholder="输入新公告标题..."
              className="col-span-2 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
            <select
              value={announcementLevel}
              onChange={(e) => {
                setAnnouncementLevel(e.target.value as typeof announcementLevel);
              }}
              className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
            >
              <option value="info">通知 (info)</option>
              <option value="warning">预警 (warning)</option>
              <option value="maintenance">维护 (maintenance)</option>
            </select>
          </div>
          <div className="flex gap-2">
            <input
              type="text"
              value={announcementBody}
              onChange={(e) => {
                setAnnouncementBody(e.target.value);
              }}
              placeholder="公告正文详情（可选）..."
              className="flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const t = announcementTitle.trim();
                if (!t) {
                  return;
                }
                const nextAnn: AnnouncementItem[] = [
                  {
                    id: `ann-${String(Date.now())}`,
                    title: t,
                    level: announcementLevel,
                    content: announcementBody.trim(),
                    date: new Date().toISOString().slice(0, 10),
                    pinned: true,
                  },
                  ...announcements,
                ];
                executeAuditedAction({
                  action: "cms.announcement.publish",
                  target: t,
                  before: {},
                  after: { title: t, level: announcementLevel },
                  onExecute: () => {
                    setAnnouncements(nextAnn);
                    setAnnouncementTitle("");
                    setAnnouncementBody("");
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminUpdateContent(buildPayload(nextAnn), totpCode);
                  },
                });
              }}
            >
              发布公告
            </Button>
          </div>
          <div className="space-y-2">
            {announcements.map((a) => (
              <div
                key={a.id}
                className="flex items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              >
                <span className="flex-1 font-medium">{a.title}</span>
                <Badge variant="cyan">{a.date}</Badge>
                <button
                  type="button"
                  aria-label="删除公告"
                  onClick={() => {
                    const nextAnn = announcements.filter((x) => x.id !== a.id);
                    executeAuditedAction({
                      action: "cms.announcement.delete",
                      target: a.title,
                      before: { id: a.id },
                      after: { deleted: true },
                      onExecute: () => {
                        setAnnouncements(nextAnn);
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateContent(buildPayload(nextAnn), totpCode);
                      },
                    });
                  }}
                  className="rounded p-1 text-[#EA3943] hover:bg-[#EA3943]/15"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* FAQ 常见问题管理 */}
      <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
        <h2 className="text-sm font-bold">官网 FAQ 常见问题增删管理</h2>
        <div className="grid gap-2 md:grid-cols-3">
          <input
            type="text"
            value={newFaqQ}
            onChange={(e) => {
              setNewFaqQ(e.target.value);
            }}
            placeholder="问题标题..."
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          />
          <input
            type="text"
            value={newFaqA}
            onChange={(e) => {
              setNewFaqA(e.target.value);
            }}
            placeholder="解答内容..."
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          />
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              if (!newFaqQ.trim() || !newFaqA.trim()) return;
              const nextFaqs = [
                ...faqs,
                { id: `faq-${String(Date.now())}`, question: newFaqQ.trim(), answer: newFaqA.trim() },
              ];
              executeAuditedAction({
                action: "cms.faq.add",
                target: newFaqQ.trim(),
                before: {},
                after: { question: newFaqQ.trim() },
                onExecute: () => {
                  setFaqs(nextFaqs);
                  setNewFaqQ("");
                  setNewFaqA("");
                },
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateContent(buildPayload(announcements, legalVersions, nextFaqs), totpCode);
                },
              });
            }}
          >
            添加 FAQ 条目
          </Button>
        </div>
        <div className="space-y-2">
          {faqs.map((f) => (
            <div
              key={f.id}
              className="flex items-start justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3.5 py-2.5"
            >
              <div>
                <div className="font-bold text-[#00E5FF]">{f.question}</div>
                <div className="mt-0.5 text-slate-300">{f.answer}</div>
              </div>
              <button
                type="button"
                aria-label="删除 FAQ"
                onClick={() => {
                  const nextFaqs = faqs.filter((x) => x.id !== f.id);
                  executeAuditedAction({
                    action: "cms.faq.delete",
                    target: f.question,
                    before: { id: f.id },
                    after: { deleted: true },
                    onExecute: () => {
                      setFaqs(nextFaqs);
                    },
                    onExecuteAsync: async (totpCode) => {
                      await apiClient.adminUpdateContent(buildPayload(announcements, legalVersions, nextFaqs), totpCode);
                    },
                  });
                }}
                className="rounded p-1 text-[#EA3943] hover:bg-[#EA3943]/15"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      </div>

      {/* 法律文本与帮助文档版本管理 */}
      <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
        <h2 className="text-sm font-bold">法律合规文本与 MDX 文档版本管理</h2>
        <div className="space-y-2">
          {legalVersions.map((lv) => (
            <div
              key={lv.doc}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-4 py-2.5"
            >
              <span className="font-bold">{lv.doc}</span>
              <div className="flex items-center gap-3">
                <input
                  type="text"
                  value={lv.version}
                  onChange={(e) => {
                    const val = e.target.value;
                    setLegalVersions((prev) =>
                      prev.map((x) => (x.doc === lv.doc ? { ...x, version: val } : x))
                    );
                  }}
                  className="lynx-mono-num w-28 rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-2.5 py-1"
                />
                <span className="text-[var(--lynx-text-muted)]">更新于 {lv.updatedAt}</span>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    executeAuditedAction({
                      action: "cms.legal_version.save",
                      target: lv.doc,
                      before: {},
                      after: { version: lv.version },
                      onExecute: () => {
                        setLegalVersions((prev) =>
                          prev.map((x) =>
                            x.doc === lv.doc ? { ...x, updatedAt: new Date().toISOString().slice(0, 10) } : x
                          )
                        );
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateContent(buildPayload(announcements, legalVersions), totpCode);
                      },
                    });
                  }}
                >
                  保存修订版本
                </Button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
