import os
import pickle
import logging

logger = logging.getLogger(__name__)

class RAGCache:
    def __init__(self, cache_dir='cache', cache_file='rag_cache.pkl'):
        self.cache_dir = cache_dir
        self.cache_file = cache_file
        self.cache_path = os.path.join(self.cache_dir, self.cache_file)
        os.makedirs(self.cache_dir, exist_ok=True)

    def get_source_files(self):
        """Retorna la lista de archivos que componen el conocimiento del bot."""
        import glob
        files = glob.glob('data/*.txt')
        return [f for f in files if os.path.exists(f)]

    def is_valid(self):
        """Verifica si el caché existe y es más reciente que los archivos fuente."""
        if not os.path.exists(self.cache_path):
            return False
        
        cache_time = os.path.getmtime(self.cache_path)
        source_files = self.get_source_files()
        
        for file in source_files:
            if os.path.getmtime(file) > cache_time:
                logger.info(f"⚠️ Archivo {file} modificado, el caché debe regenerarse.")
                return False
        return True

    def load(self):
        """Carga los chunks y embeddings desde el archivo de caché."""
        if not self.is_valid():
            return None
        
        try:
            with open(self.cache_path, 'rb') as f:
                data = pickle.load(f)
                return data.get('chunks'), data.get('embeddings')
        except Exception as e:
            logger.warning(f"⚠️ Error cargando caché: {e}")
            return None

    def save(self, chunks, embeddings):
        """Guarda los chunks y embeddings en el archivo de caché."""
        try:
            data = {
                'chunks': chunks,
                'embeddings': embeddings
            }
            with open(self.cache_path, 'wb') as f:
                pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
            logger.info(f"💾 Caché guardado exitosamente en {self.cache_path}")
            return True
        except Exception as e:
            logger.error(f"❌ Error guardando caché: {e}")
            return False
