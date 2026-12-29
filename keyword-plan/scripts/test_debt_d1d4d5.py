#!/usr/bin/env python3
"""Tampered mini-tests for D1/D2/D4/D5 (generic synthetic fixtures, no external API)."""
from __future__ import annotations
import csv, json, shutil, subprocess, sys, tempfile
from pathlib import Path
import openpyxl, yaml

SCRIPTS = Path(__file__).resolve().parent


def run(*args, expect=None):
    cp = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)
    out = cp.stdout + cp.stderr
    if expect is not None and cp.returncode != expect:
        raise AssertionError(f"exit {cp.returncode}!={expect}: {' '.join(map(str,args))}\n{out}")
    return cp.returncode, out


def load(p):
    return yaml.safe_load(Path(p).read_text(encoding='utf-8'))


def main():
    BRAND = 'альфа'
    LATIN = 'alpha'
    SITE = 'https://example.test'
    REGION = 'Тестовый регион'
    RID = 10001
    P_PHOTO = f'{BRAND} фото'
    P_STONE = f'{BRAND} камень'
    P_GLUE = f'{BRAND} клей'
    P_OTHER = f'{LATIN} t 107'
    P_STALE = f'{BRAND} нордвег'
    P_MINUS = f'завод {BRAND} адрес'

    with tempfile.TemporaryDirectory(prefix='kp-debt-') as d:
        tmp = Path(d)
        root = tmp / 'd1'
        (root/'data/raw').mkdir(parents=True)
        with (root/'data/wordstat.csv').open('w', encoding='utf-8', newline='') as f:
            w = csv.DictWriter(f, fieldnames=['query_id','action','requested_phrase','region','region_name','type','device','phrase','count','impressions','status','date_collected','source_file'])
            w.writeheader()
            for phrase, qid in [(P_PHOTO,'q1'),(P_STONE,'q1'),(P_GLUE,'q1'),(P_OTHER,'q2')]:
                w.writerow({'query_id':qid,'action':'wordstat.top_requests.get','requested_phrase':BRAND,'region':RID,'region_name':REGION,'type':'all','device':'all','phrase':phrase,'count':1,'impressions':100,'status':'ok','date_collected':'2026-12-01','source_file':'data/raw/ws.json'})
        (root/'data/brands.yaml').write_text(yaml.safe_dump({'schema_version':1,'confirmed':True,'cyrillic':[BRAND],'latin':[LATIN],'legal':[],'typos':[],'homonyms':[],'own_brands':[{'name':BRAND,'latin':LATIN}]}, allow_unicode=True), encoding='utf-8')
        (root/'data/products.yaml').write_text(yaml.safe_dump({'schema_version':1,'status':'done','catalog_url':f'{SITE}/catalog/','nodes':[{'group':'Тестовая категория','title':'Тестовая категория','status':'done','http_status':200,'url':f'{SITE}/catalog/','source':'manual'}],'evidence':[]}, allow_unicode=True), encoding='utf-8')
        (root/'data/brief.resolved.yaml').write_text(yaml.safe_dump({'schema_version':1,'client':BRAND,'brand':BRAND,'site':SITE,'geo':[{'name':REGION,'region_id':RID}],'open_questions':[],'catalog':{'status':'done','url':f'{SITE}/catalog/'},'thresholds':{'min_freq':1}}, allow_unicode=True), encoding='utf-8')
        (root/'state.yaml').write_text(yaml.safe_dump({'schema_version':1,'run_status':'in_progress','gates':{},'decision_log':[],'evidence':[]}, allow_unicode=True), encoding='utf-8')
        prev = {'schema_version':1,'phrases':[
            {'phrase':ph,'freq':1,'clean_count':1,'cluster':'1.1 Навигационный','phrase_status':'Кандидат','decision_status':'Кандидат','reason_id':'R_manual_demote_no_serp_evidence','campaign':None,'group':None,'geo':REGION,'landing_url':None,'landing_status':'not_done'}
            for ph in (P_PHOTO, P_STONE, P_GLUE, P_OTHER)
        ]}
        (root/'data/semantic-core.prev.yaml').write_text(yaml.safe_dump(prev, allow_unicode=True, sort_keys=False), encoding='utf-8')
        serp = {'schema_version':1,'canonical':True,
            'landing_checks':[
                {'query':f'завод {BRAND} официальный сайт','region':REGION,'url':SITE,'campaign':'BRAND_SEARCH','verdict':'passed','raw':'data/raw/g9_search_001.json'},
                {'query':f'{BRAND} каталог','region':REGION,'url':f'{SITE}/catalog/','campaign':'PRODUCT_SEARCH','verdict':'passed','raw':'data/raw/g9_search_002.json'},
            ],
            'evidence':[
                {'query':P_PHOTO,'verdict':'brand_nav','covered_phrases':[P_PHOTO],'note':'synthetic serp','decisions':[{'phrase':P_PHOTO,'phrase_status':'Включить','decision_status':None,'reason_id':'R4_brand_nav_serp','cluster':'1.1 Навигационный'}]},
                {'query':P_STONE,'verdict':'product_brand','covered_phrases':[P_STONE],'note':'synthetic serp','decisions':[{'phrase':P_STONE,'phrase_status':'Включить','decision_status':None,'reason_id':'R6_brand_product_serp','cluster':'2.1 Брендовый категорийный'}]},
                {'query':P_GLUE,'verdict':'other_brand','covered_phrases':[P_GLUE],'note':'synthetic serp','decisions':[{'phrase':P_GLUE,'phrase_status':'Исключить','decision_status':'Омоним/Исключить','reason_id':'other_brand','cluster':None}]},
                {'query':P_OTHER,'verdict':'other_brand','covered_phrases':[P_OTHER],'note':'synthetic serp','decisions':[{'phrase':P_OTHER,'phrase_status':'Исключить','decision_status':'Омоним/Исключить','reason_id':'other_brand_fitness','cluster':None}]},
            ]}
        (root/'data/serp-evidence.yaml').write_text(yaml.safe_dump(serp, allow_unicode=True, sort_keys=False), encoding='utf-8')
        run(SCRIPTS/'clusterize.py','--root',root,'--rebuild','--import-decisions',root/'data/semantic-core.prev.yaml','--scope','brand','--skip-sub', expect=0)
        core = load(root/'data/semantic-core.yaml')
        by = {p['phrase'].lower(): p for p in core['phrases']}
        assert by[P_PHOTO]['phrase_status'] == 'Включить'
        assert by[P_STONE]['phrase_status'] == 'Включить'
        assert by[P_GLUE]['phrase_status'] == 'Исключить'
        assert by[P_OTHER]['phrase_status'] == 'Исключить'
        print('D1 canonical evidence: PASS (no demotion)')

        root2 = tmp/'d1_tampered'
        shutil.copytree(root, root2)
        (root2/'data/serp-evidence.yaml').write_text(yaml.safe_dump({'schema_version':1,'evidence':[]}, allow_unicode=True), encoding='utf-8')
        run(SCRIPTS/'clusterize.py','--root',root2,'--rebuild','--import-decisions',root2/'data/semantic-core.prev.yaml','--scope','brand','--skip-sub', expect=0)
        by2 = {p['phrase'].lower(): p for p in load(root2/'data/semantic-core.yaml')['phrases']}
        assert by2[P_PHOTO]['phrase_status'] == 'Кандидат'
        assert by2[P_GLUE]['phrase_status'] == 'Кандидат'
        print('D1 tampered (evidence removed): demotion occurs => test catches override: PASS')

        root3 = tmp/'d2'
        shutil.copytree(root, root3)
        prev2 = load(root3/'data/semantic-core.prev.yaml')
        prev2['phrases'].append({'phrase':P_STALE,'freq':1,'clean_count':1,'cluster':None,'phrase_status':'Исключить','decision_status':'Омоним/Исключить','reason_id':'homonym_person','campaign':None,'group':None,'geo':REGION,'landing_url':None,'landing_status':'not_done','comment':'Омоним'})
        (root3/'data/semantic-core.prev.yaml').write_text(yaml.safe_dump(prev2, allow_unicode=True, sort_keys=False), encoding='utf-8')
        run(SCRIPTS/'clusterize.py','--root',root3,'--rebuild','--import-decisions',root3/'data/semantic-core.prev.yaml','--scope','brand','--skip-sub', expect=0)
        by3 = {p['phrase'].lower(): p for p in load(root3/'data/semantic-core.yaml')['phrases']}
        assert P_STALE in by3 and by3[P_STALE]['phrase_status'] == 'Исключить' and by3[P_STALE].get('stale') is True
        print('D2 absent-in-CSV kept as stale: PASS')

        root4 = tmp/'d4'
        (root4/'data').mkdir(parents=True)
        wb = openpyxl.Workbook(); wb.remove(wb.active)
        ws = wb.create_sheet('Сводка'); ws.append(['k','v'])
        ws2 = wb.create_sheet('Фразы'); ws2.append(['Запрос','Запросы со словами','Число запросов','Кластер ядра','Кампания','Группа','Гео','SERP проверка','Статус','Статус решения','Причина','legacy_label','Комментарий'])
        ws2.append([P_MINUS,P_MINUS,10,'1.1 Навигационный','BRAND','Навигационный',REGION,'ok','Включить',None,'R4',None,''])
        ws3 = wb.create_sheet('Минус-фразы'); ws3.append(['Минус-фраза','Кампания','Группа','Назначение','Комментарий'])
        ws3.append(['адрес','BRAND',None,'test','test'])
        ws4 = wb.create_sheet('Семантическое ядро'); ws4.append(['Исходная фраза','Кросс-минус','Число запросов','Кластер ядра','Кампания','Группа','Посадочная страница','legacy_label','raw_query_id'])
        ws4.append([P_MINUS,P_MINUS,10,'1.1 Навигационный','BRAND','Навигационный',SITE,None,'q1'])
        for name, hdr in [('Леммы',['Кластер ядра','Word','Lemma','CountLemmas','SumWeightParts','Weight','Status']),
                          ('Структура',['Кластер ядра','Группа','Фраза','Число запросов','% группы в кластере','% AdGroup в ядре']),
                          ('Динамика',['Кластер ядра','Месяц / Запрос']),('Прогноз',['Показатель'])]:
            s = wb.create_sheet(name); s.append(hdr)
        wb.save(root4/'plan.xlsx')
        (root4/'data/brief.resolved.yaml').write_text(yaml.safe_dump({'site':SITE}, allow_unicode=True), encoding='utf-8')
        (root4/'data/brands.yaml').write_text(yaml.safe_dump({'cyrillic':[BRAND],'latin':[LATIN]}, allow_unicode=True), encoding='utf-8')
        (root4/'data/minus-phrases.yaml').write_text(yaml.safe_dump({'schema_version':1,'levels':{'campaign':[{'campaign':'BRAND','minus_phrase':'адрес','reason':'test'}],'ad_group':[],'frequency':[]}}, allow_unicode=True), encoding='utf-8')
        (root4/'state.yaml').write_text(yaml.safe_dump({'schema_version':1,'run_status':'in_progress','gates':{},'decision_log':[],'evidence':[]}, allow_unicode=True), encoding='utf-8')
        rc, out = run(SCRIPTS/'validate.py','--root',root4,'--xlsx',root4/'plan.xlsx')
        assert rc == 1 and 'G5' in out and 'адрес' in out and 'конфликтует' in out, out[-600:]
        print('D4 tampered (included phrase matches campaign minus): G5 fail: PASS')
        (root4/'data/minus-phrases.yaml').write_text(yaml.safe_dump({'schema_version':1,'levels':{'campaign':[{'campaign':'BRAND','minus_phrase':'вакансии','reason':'test'}],'ad_group':[],'frequency':[]}}, allow_unicode=True), encoding='utf-8')
        rc2, out2 = run(SCRIPTS/'validate.py','--root',root4,'--xlsx',root4/'plan.xlsx')
        assert not ('конфликтует' in out2 and 'адрес' in out2), out2[-600:]
        print('D4 clean: PASS')

        root5 = tmp/'d5'
        shutil.copytree(root, root5)
        st = load(root5/'state.yaml')
        st['last_rebuild_at'] = '2099-01-01T00:00:00Z'
        st['gates'] = {f'G{i}':'passed' for i in range(11)}
        (root5/'state.yaml').write_text(yaml.safe_dump(st, allow_unicode=True), encoding='utf-8')
        (root5/'data/dynamics.json').write_text(json.dumps({'schema_version':1,'months':[],'phrases':[]}), encoding='utf-8')
        (root5/'data/forecast.yaml').write_text(yaml.safe_dump({'schema_version':1,'clusters':{}}, allow_unicode=True), encoding='utf-8')
        run(SCRIPTS/'lemmas.py','--root',root5, expect=0)
        run(SCRIPTS/'cross_minus.py','--root',root5, expect=0)
        run(SCRIPTS/'build_xlsx.py','--root',root5, expect=0)
        run(SCRIPTS/'validate.py','--root',root5)
        st2 = load(root5/'state.yaml')
        assert st2['gates'].get('G7') == 'not_done' and st2['gates'].get('G8') == 'not_done' and st2.get('run_status') != 'done'
        print('D5 rebuild inheritance blocked (G7/G8 not_done, run_status!=done): PASS')

    print('ALL D1/D2/D4/D5 TAMPERED TESTS PASSED')
    return 0


if __name__ == '__main__':
    if '--help' in sys.argv:
        print('Usage: test_debt_d1d4d5.py  (runs D1/D2/D4/D5 tampered mini-tests)')
        sys.exit(0)
    sys.exit(main())
