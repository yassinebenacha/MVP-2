"""Article-level grouped cross-validation for NoiseCleaner (reproducible).
Run: python docs/evaluate.py  (from MVP-2/backend dir: python ../docs/evaluate.py)
Splits by article so no article appears in both train and test (see validation_report.md, section 4C)."""
import json, numpy as np
from sentence_transformers import SentenceTransformer
from sklearn.svm import LinearSVC
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from sklearn.metrics import precision_recall_fscore_support, accuracy_score
d = json.load(open('noisecleaner_dataset_mvp_fixed.json'))
X, y, g, lang = [], [], [], []
for a in d:
    for s, l in zip(a['segments'], a['labels']):
        X.append(s); y.append(l); g.append(a['article_id'].rsplit('_',1)[0]+'_'+a['article_id'].split('_')[-1]); lang.append(a['article_id'].split('_')[0])
# group variants of the same story is not tracked in IDs, so groups are article IDs (conservative variants noted in report)
E = SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2').encode(X, show_progress_bar=False)
y = np.array(y); g = np.array(g); lang = np.array(lang)
res = {}
for name, mk in [('Linear SVM', lambda: LinearSVC(class_weight='balanced', max_iter=10000, random_state=42)),
                 ('Logistic Regression', lambda: LogisticRegression(class_weight='balanced', max_iter=1000, random_state=42))]:
    pred = np.zeros_like(y)
    for tr, te in GroupKFold(n_splits=6).split(E, y, g):
        m = mk().fit(E[tr], y[tr]); pred[te] = m.predict(E[te])
    p, r, f, _ = precision_recall_fscore_support(y, pred, labels=[1], average=None)
    pn, rn, fn, _ = precision_recall_fscore_support(y, pred, labels=[0], average=None)
    out = {'accuracy': round(accuracy_score(y, pred), 3), 'content_precision': round(float(p[0]),3), 'content_recall': round(float(r[0]),3), 'content_f1': round(float(f[0]),3),
           'noise_recall': round(float(rn[0]),3), 'noise_f1': round(float(fn[0]),3)}
    out['per_language_accuracy'] = {l: round(accuracy_score(y[lang==l], pred[lang==l]), 3) for l in ['ar','fr','en']}
    res[name] = out
print(json.dumps({'n_segments': int(len(y)), 'n_articles': len(set(g)), 'folds': 6, 'results': res}, indent=2))
