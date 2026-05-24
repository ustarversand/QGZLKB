#!/bin/bash
# 清关看板 — 数据库维护脚本
# 每周日03:15 执行 VACUUM + REINDEX
# 保持查询性能

DB="/opt/data/workspace/customs-clearance-dashboard/data/customs_clearance.db"

if [ ! -f "$DB" ]; then
    echo "❌ 数据库不存在: $DB"
    exit 1
fi

echo "=== 清关看板 DB 维护 ==="
echo "时间: $(date '+%Y-%m-%d %H:%M:%S')"
echo ""

# 数据库大小
SIZE_BEFORE=$(du -h "$DB" | cut -f1)
echo "📊 维护前大小: $SIZE_BEFORE"

# VACUUM（回收空间）
echo "🔧 执行 VACUUM..."
sqlite3 "$DB" "VACUUM;"
echo "   ✅ VACUUM 完成"

# REINDEX（重建索引）
echo "🔧 执行 REINDEX..."
sqlite3 "$DB" "REINDEX;"
echo "   ✅ REINDEX 完成"

# 分析统计信息
echo "🔧 执行 ANALYZE..."
sqlite3 "$DB" "ANALYZE;"
echo "   ✅ ANALYZE 完成"

SIZE_AFTER=$(du -h "$DB" | cut -f1)
echo ""
echo "📊 维护后大小: $SIZE_AFTER"
echo "📊 回收空间: $(du -b "$DB" | awk '{print $1}' | xargs -I{} sh -c 'echo "scale=2; ('$SIZE_BEFORE'-'$SIZE_AFTER')/1048576" | bc')MB"
echo "=== 维护完成 ==="
