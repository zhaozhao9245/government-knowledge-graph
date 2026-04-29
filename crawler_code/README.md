# 县级政府组织机构爬虫

## 目录

- `crawler_code/`
  - 爬虫代码和配置
- `crawler_data/`
  - 运行结果 CSV

## 依赖

```bash
pip install requests beautifulsoup4
```

## 运行

```bash
python crawler_code/county_org_crawler_csv.py --config crawler_code/sites.json --site qinshui --output crawler_data/qinshui_departments.csv
```

调试时只跑 1 个部门：

```bash
python crawler_code/county_org_crawler_csv.py --config crawler_code/sites.json --site qinshui --max-departments 1 --log-level DEBUG
```

## 迁移到其他县

统一在 `crawler_code/sites.json` 里增加一个站点配置项。

运行时通过 `--site` 选择：

```bash
python crawler_code/county_org_crawler_csv.py --config crawler_code/sites.json --site lingchuan --output crawler_data/lingchuan_departments.csv
```

如果新站首页和栏目命名接近，一般不需要改代码。
